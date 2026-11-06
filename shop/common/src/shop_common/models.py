"""Cymbal Store（アパレル EC）の商品カタログ・会員ランク・カート試算・注文モデル定義。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

BRAND_NAME = "Cymbal Store"
BRAND_TAGLINE = "ニットウェア & デイリーワードローブ（WOMEN / MEN）"

MemberTier = Literal["regular", "silver", "gold", "vip"]
GenderCollection = Literal["women", "men", "unisex"]
ApparelCategory = Literal[
    "knitwear", "outerwear", "jackets", "tops", "bottoms", "accessories"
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
    "regular": "レギュラー",
    "silver": "シルバー",
    "gold": "ゴールド",
    "vip": "VIP",
}

COUPONS: dict[str, dict[str, int | str]] = {
    "AUTUMN10": {"rate_pct": 10, "label": "秋冬コレクション 10% OFF"},
    "VIP20": {"rate_pct": 20, "label": "VIP 会員限定 20% OFF"},
    "BUNDLE30": {"rate_pct": 30, "label": "2点以上まとめ割 30% OFF"},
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
    gender: GenderCollection = "unisex"
    category: ApparelCategory
    is_featured_knit: bool = False
    price_jpy: int = Field(gt=0)
    material: str
    description: str
    badge: str = ""
    rating: float = Field(ge=0.0, le=5.0)
    review_count: int = Field(ge=0)
    image_url: str
    svg_motif: str = "knit"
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
        id="prd-merino-knit",
        name="メリノウール リブクルーネックニット",
        subtitle="Merino Wool Ribbed Crewneck",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=24000,
        material="エクストラファインメリノウール 100%",
        description="19.5マイクロンのメリノウールを使用したリブ編みクルーネック。ジャケットやコートのインナーにも収まりの良い中肉厚。",
        rating=4.8,
        review_count=214,
        image_url="/static/images/products/prd-merino-knit.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="KNIT-IVR-S", size="S", color="アイボリー", color_hex="#EFEAD8", stock=15),
            ProductVariant(sku="KNIT-IVR-M", size="M", color="アイボリー", color_hex="#EFEAD8", stock=20),
            ProductVariant(sku="KNIT-NVY-M", size="M", color="キャメル", color_hex="#C69C72", stock=14),
            ProductVariant(sku="KNIT-NVY-L", size="L", color="キャメル", color_hex="#C69C72", stock=9),
        ],
    ),
    Product(
        id="prd-wool-overcoat",
        name="ウールカシミヤ リバーコート",
        subtitle="Wool Cashmere Belted River Coat",
        gender="women",
        category="outerwear",
        price_jpy=68000,
        material="バージンウール 85% / カシミヤ 15%",
        description="裏地を省いたリバー仕立てのベルテッドロングコート。軽やかな着心地と保温性を両立。",
        rating=4.9,
        review_count=128,
        image_url="/static/images/products/prd-wool-overcoat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="COT-CML-S", size="S", color="キャメル", color_hex="#C19A6B", stock=11),
            ProductVariant(sku="COT-CML-M", size="M", color="キャメル", color_hex="#C19A6B", stock=14),
            ProductVariant(sku="COT-ESP-M", size="M", color="エスプレッソ", color_hex="#4A3728", stock=10),
        ],
    ),
    Product(
        id="prd-broadcloth-shirt",
        name="ポプリン レギュラーカラーシャツ",
        subtitle="Organic Poplin Regular Collar Shirt",
        gender="men",
        category="tops",
        price_jpy=21000,
        material="オーガニックコットン 100%",
        description="洗いざらしでも上品に着られる高密度ポプリンシャツ。1枚着にもニットのインナーにも重宝します。",
        rating=4.7,
        review_count=198,
        image_url="/static/images/products/prd-broadcloth-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SHT-WHT-S", size="S", color="エクリュ", color_hex="#F4EFE6", stock=18),
            ProductVariant(sku="SHT-WHT-M", size="M", color="エクリュ", color_hex="#F4EFE6", stock=24),
            ProductVariant(sku="SHT-WHT-L", size="L", color="エクリュ", color_hex="#F4EFE6", stock=15),
            ProductVariant(sku="SHT-SND-M", size="M", color="サンドベージュ", color_hex="#D8C6B0", stock=12),
        ],
    ),
    Product(
        id="prd-wide-trousers",
        name="ウール 2プリーツ ワイドパンツ",
        subtitle="Wool Flannel Two-Pleat Wide Trousers",
        gender="women",
        category="bottoms",
        price_jpy=29000,
        material="バージンウール 98% / ポリウレタン 2%",
        description="落ち感のあるウールフランネルの2タックワイドパンツ。ウエスト後ろはゴム仕様。",
        rating=4.8,
        review_count=163,
        image_url="/static/images/products/prd-wide-trousers.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="TRS-GRY-S", size="S", color="オートミール", color_hex="#D6C9B6", stock=11),
            ProductVariant(sku="TRS-GRY-M", size="M", color="オートミール", color_hex="#D6C9B6", stock=18),
            ProductVariant(sku="TRS-GRY-L", size="L", color="グレージュ", color_hex="#9E9284", stock=12),
        ],
    ),
    Product(
        id="prd-tailored-jacket",
        name="フランネル 2ボタンジャケット",
        subtitle="Wool Flannel Soft Tailored Jacket",
        gender="men",
        category="jackets",
        price_jpy=52000,
        material="ウール 98% / ポリウレタン 2%",
        description="肩パッドを省いたアンコン仕立てのフランネルジャケット。ニットの上からも快適に羽織れます。",
        rating=4.7,
        review_count=86,
        image_url="/static/images/products/prd-tailored-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="JKT-BRN-M", size="M", color="モカブラウン", color_hex="#695140", stock=13),
            ProductVariant(sku="JKT-BRN-L", size="L", color="モカブラウン", color_hex="#695140", stock=14),
            ProductVariant(sku="JKT-SND-M", size="M", color="サンドグレージュ", color_hex="#B8AA99", stock=10),
        ],
    ),
    Product(
        id="prd-cashmere-stole",
        name="カシミヤ 大判フリンジストール",
        subtitle="Pure Cashmere Oversized Stole",
        gender="unisex",
        category="accessories",
        is_featured_knit=True,
        price_jpy=28000,
        material="カシミヤ 100%（200cm × 70cm）",
        description="男女問わず使える大判サイズのカシミヤストール。首元に巻いても肩から羽織っても様になります。",
        rating=4.9,
        review_count=175,
        image_url="/static/images/products/prd-cashmere-stole.png",
        svg_motif="stole",
        variants=[
            ProductVariant(sku="STL-BGE-F", size="FREE", color="ヘザーベージュ", color_hex="#D5C3AA", stock=18),
            ProductVariant(sku="STL-CML-F", size="FREE", color="キャメル", color_hex="#B98B5E", stock=14),
        ],
    ),
    Product(
        id="prd-mohair-cardigan",
        name="モヘア Vネックカーディガン",
        subtitle="Kid Mohair V-Neck Cardigan",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=48000,
        material="キッドモヘア 55% / ナイロン 30% / ウール 15%",
        description="起毛感のあるキッドモヘアをローゲージで編み上げたVネックカーディガン。水牛調ボタン仕様。",
        rating=4.9,
        review_count=142,
        image_url="/static/images/products/prd-mohair-cardigan.png",
        svg_motif="cardigan",
        variants=[
            ProductVariant(sku="CRD-TER-S", size="S", color="テラコッタ", color_hex="#B86B43", stock=12),
            ProductVariant(sku="CRD-TER-M", size="M", color="テラコッタ", color_hex="#B86B43", stock=15),
            ProductVariant(sku="CRD-OAT-M", size="M", color="オートミール", color_hex="#E3D7C5", stock=11),
        ],
    ),
    Product(
        id="prd-tech-trench",
        name="コットンギャバジン トレンチコート",
        subtitle="Cotton Gabardine Oversized Trench Coat",
        gender="men",
        category="outerwear",
        price_jpy=84000,
        material="高密度コットンギャバジン 100%（撥水加工）",
        description="厚手のニットの上からも羽織りやすいラグランスリーブのトレンチコート。",
        rating=4.8,
        review_count=92,
        image_url="/static/images/products/prd-tech-trench.png",
        svg_motif="trench",
        variants=[
            ProductVariant(sku="TRN-BGE-S", size="S", color="ベージュ", color_hex="#D2BFA3", stock=10),
            ProductVariant(sku="TRN-BGE-M", size="M", color="ベージュ", color_hex="#D2BFA3", stock=14),
            ProductVariant(sku="TRN-BGE-L", size="L", color="ベージュ", color_hex="#D2BFA3", stock=12),
        ],
    ),
    Product(
        id="prd-silk-shirt",
        name="ウォッシュドシルク ギャザーブラウス",
        subtitle="Washed Silk Gathered Blouse",
        gender="women",
        category="tops",
        price_jpy=38000,
        material="シルク 100%",
        description="控えめな光沢と落ち感のあるウォッシュドシルクブラウス。襟元の細かなギャザーがポイント。",
        rating=4.8,
        review_count=94,
        image_url="/static/images/products/prd-silk-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SLK-APR-S", size="S", color="アプリコットベージュ", color_hex="#E2B99B", stock=11),
            ProductVariant(sku="SLK-APR-M", size="M", color="アプリコットベージュ", color_hex="#E2B99B", stock=15),
            ProductVariant(sku="SLK-IVR-M", size="M", color="アイボリー", color_hex="#F3EDE2", stock=10),
        ],
    ),
    Product(
        id="prd-selvedge-denim",
        name="コットンツイル ワイドチノパンツ",
        subtitle="Organic Cotton Twill Wide Chino",
        gender="men",
        category="bottoms",
        price_jpy=28000,
        material="オーガニックコットンツイル 100%",
        description="しっかりとした厚みがありながら柔らかく履き馴染むワイドチノ。汎用性の高いウォームカーキ。",
        rating=4.9,
        review_count=142,
        image_url="/static/images/products/prd-selvedge-denim.png",
        svg_motif="denim",
        variants=[
            ProductVariant(sku="CHN-KHK-S", size="S", color="ウォームカーキ", color_hex="#B59F82", stock=12),
            ProductVariant(sku="CHN-KHK-M", size="M", color="ウォームカーキ", color_hex="#B59F82", stock=16),
            ProductVariant(sku="CHN-KHK-L", size="L", color="ウォームカーキ", color_hex="#B59F82", stock=14),
        ],
    ),
    Product(
        id="prd-leather-biker",
        name="スエード ボアカラーブルゾン",
        subtitle="Suede Shearling Collar Short Blouson",
        gender="women",
        category="jackets",
        price_jpy=98000,
        material="ゴートスエード 100%（襟ボア取り外し可）",
        description="しなやかなゴートスエードにボア襟を合わせたショートブルゾン。ワイドパンツやスカートと好相性。",
        rating=4.9,
        review_count=53,
        image_url="/static/images/products/prd-leather-biker.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="LTH-CGN-S", size="S", color="コニャック", color_hex="#9C5B34", stock=10),
            ProductVariant(sku="LTH-CGN-M", size="M", color="コニャック", color_hex="#9C5B34", stock=12),
        ],
    ),
    Product(
        id="prd-leather-tote",
        name="フルグレインレザー トートバッグ",
        subtitle="Full-Grain Leather Soft Tote",
        gender="unisex",
        category="accessories",
        price_jpy=46000,
        material="カウレザー 100%",
        description="A4書類や14インチPCが収まるレザートートバッグ。柔らかなシボ革仕立て。",
        rating=4.9,
        review_count=74,
        image_url="/static/images/products/prd-leather-tote.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BAG-AMB-F", size="FREE", color="アンバーブラウン", color_hex="#8C5332", stock=14),
            ProductVariant(sku="BAG-TAU-F", size="FREE", color="トープ", color_hex="#9F8E7C", stock=10),
        ],
    ),
    Product(
        id="prd-cable-knit",
        name="シェットランド アランニット",
        subtitle="Shetland Wool Cable Crewneck",
        gender="men",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=34000,
        material="英国羊毛 シェットランドウール 100%",
        description="立体的なケーブル編みが特徴のシェットランドウールセーター。程よくゆとりのあるボックスシルエット。",
        rating=4.9,
        review_count=118,
        image_url="/static/images/products/prd-cable-knit.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CBL-OAT-M", size="M", color="オートミール", color_hex="#DFD3C3", stock=16),
            ProductVariant(sku="CBL-OAT-L", size="L", color="オートミール", color_hex="#DFD3C3", stock=18),
            ProductVariant(sku="CBL-BRN-L", size="L", color="ウォームブラウン", color_hex="#6E523E", stock=10),
        ],
    ),
    Product(
        id="prd-chester-coat",
        name="ダブルブレスト チェスターコート",
        subtitle="Wool Melton Double-Breasted Overcoat",
        gender="men",
        category="outerwear",
        price_jpy=82000,
        material="ウール 90% / カシミヤ 10%",
        description="重厚感のあるメルトン生地を用いたダブルブレストのロングコート。スーツの上からも着用可能。",
        rating=4.8,
        review_count=77,
        image_url="/static/images/products/prd-chester-coat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="CHS-CHR-M", size="M", color="チャコール", color_hex="#363534", stock=11),
            ProductVariant(sku="CHS-CHR-L", size="L", color="チャコール", color_hex="#363534", stock=13),
        ],
    ),
    Product(
        id="prd-white-dress-shirt",
        name="ブロード ワイドカラーシャツ",
        subtitle="120/2 Broadcloth Dress Shirt",
        gender="men",
        category="tops",
        price_jpy=22000,
        material="スーピマコットン 100%",
        description="細番手120双糸を使用したクリーンなホワイトシャツ。ジャケットスタイルにもカジュアルにも対応。",
        rating=4.8,
        review_count=134,
        image_url="/static/images/products/prd-white-dress-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="WDS-WHT-S", size="S", color="ホワイト", color_hex="#F8F7F4", stock=16),
            ProductVariant(sku="WDS-WHT-M", size="M", color="ホワイト", color_hex="#F8F7F4", stock=20),
            ProductVariant(sku="WDS-WHT-L", size="L", color="ホワイト", color_hex="#F8F7F4", stock=16),
        ],
    ),
    Product(
        id="prd-pleated-skirt",
        name="ウールツイル プリーツスカート",
        subtitle="Wool Twill Accordion Pleated Skirt",
        gender="women",
        category="bottoms",
        price_jpy=34000,
        material="ウール 100%",
        description="歩くたびに揺れるアコーディオンプリーツのミディ丈スカート。ニットとのコーディネートに最適。",
        rating=4.9,
        review_count=87,
        image_url="/static/images/products/prd-pleated-skirt.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="SKT-CML-S", size="S", color="キャメルベージュ", color_hex="#C6A279", stock=14),
            ProductVariant(sku="SKT-CML-M", size="M", color="キャメルベージュ", color_hex="#C6A279", stock=16),
        ],
    ),
    Product(
        id="prd-tweed-jacket",
        name="ノーカラー ツイードジャケット",
        subtitle="Collarless Wool Tweed Jacket",
        gender="women",
        category="jackets",
        price_jpy=54000,
        material="ウール 72% / コットン 18% / ナイロン 10%",
        description="アイボリーとベージュの糸を織り交ぜたツイードジャケット。デニムにもスラックスにも馴染む1着。",
        rating=4.8,
        review_count=67,
        image_url="/static/images/products/prd-tweed-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="TWD-IVR-S", size="S", color="アイボリーミックス", color_hex="#E8DFD1", stock=12),
            ProductVariant(sku="TWD-IVR-M", size="M", color="アイボリーミックス", color_hex="#E8DFD1", stock=15),
        ],
    ),
    Product(
        id="prd-chelsea-boots",
        name="スエード サイドゴアブーツ",
        subtitle="Suede Calfskin Chelsea Boots",
        gender="unisex",
        category="accessories",
        price_jpy=64000,
        material="撥水カウスエード / ラバーソール",
        description="返りの良いソールで歩きやすいスエードサイドゴアブーツ。エスプレッソブラウン。",
        rating=4.9,
        review_count=88,
        image_url="/static/images/products/prd-chelsea-boots.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BTS-ESP-S", size="S", color="エスプレッソ", color_hex="#4F3829", stock=11),
            ProductVariant(sku="BTS-ESP-M", size="M", color="エスプレッソ", color_hex="#4F3829", stock=14),
            ProductVariant(sku="BTS-ESP-L", size="L", color="エスプレッソ", color_hex="#4F3829", stock=10),
        ],
    ),
    Product(
        id="prd-cashmere-turtle",
        name="カシミヤ タートルネックニット",
        subtitle="Cashmere Relaxed Turtleneck",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=56000,
        material="カシミヤ 100%",
        description="首元を締め付けないリラックスフィットのタートルネック。7ゲージのふっくらとした編み地。",
        rating=4.9,
        review_count=156,
        image_url="/static/images/products/prd-cashmere-turtle.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CSH-CML-S", size="S", color="キャメル", color_hex="#C8A47E", stock=11),
            ProductVariant(sku="CSH-CML-M", size="M", color="キャメル", color_hex="#C8A47E", stock=14),
            ProductVariant(sku="CSH-IVR-M", size="M", color="ミルクアイボリー", color_hex="#F2ECE1", stock=12),
        ],
    ),
    Product(
        id="prd-balmacaan-coat",
        name="シャンブレー バルマカーンコート",
        subtitle="Chambray Gabardine Balmacaan Coat",
        gender="unisex",
        category="outerwear",
        price_jpy=76000,
        material="コットン 70% / ポリエステル 30%",
        description="比翼仕立てのすっきりとしたステンカラーコート。取り外し可能なウールライナー付き。",
        rating=4.7,
        review_count=89,
        image_url="/static/images/products/prd-balmacaan-coat.png",
        svg_motif="trench",
        variants=[
            ProductVariant(sku="BLM-STN-S", size="S", color="ストーン", color_hex="#9D978E", stock=12),
            ProductVariant(sku="BLM-STN-M", size="M", color="ストーン", color_hex="#9D978E", stock=16),
            ProductVariant(sku="BLM-STN-L", size="L", color="ストーン", color_hex="#9D978E", stock=12),
        ],
    ),
    Product(
        id="prd-silk-regular-shirt",
        name="シルクサテン レギュラーカラーシャツ",
        subtitle="Silk Satin Relaxed Shirt",
        gender="women",
        category="tops",
        price_jpy=39000,
        material="マルベリーシルク 100%",
        description="シャンパンベージュの滑らかなシルクシャツ。羽織りとしても着用しやすいリラックスフィット。",
        rating=4.9,
        review_count=81,
        image_url="/static/images/products/prd-silk-regular-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SRS-CHM-S", size="S", color="シャンパン", color_hex="#E6DEC8", stock=12),
            ProductVariant(sku="SRS-CHM-M", size="M", color="シャンパン", color_hex="#E6DEC8", stock=15),
        ],
    ),
    Product(
        id="prd-satin-skirt",
        name="ヴィンテージサテン フレアスカート",
        subtitle="Vintage Satin Long Flare Skirt",
        gender="women",
        category="bottoms",
        price_jpy=26000,
        material="アセテート 100%",
        description="マットな光沢のサテン生地を使用したロングフレアスカート。ローゲージニットと好相性。",
        rating=4.8,
        review_count=104,
        image_url="/static/images/products/prd-satin-skirt.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="STN-ECR-S", size="S", color="シャンパンエクリュ", color_hex="#EAE0CE", stock=15),
            ProductVariant(sku="STN-ECR-M", size="M", color="シャンパンエクリュ", color_hex="#EAE0CE", stock=18),
        ],
    ),
    Product(
        id="prd-charcoal-blazer",
        name="ウールギャバジン テーラードジャケット",
        subtitle="Wool Gabardine Single Blazer",
        gender="men",
        category="jackets",
        price_jpy=56000,
        material="ウールギャバジン 100%",
        description="通年着用しやすいウールギャバジン生地のシングルジャケット。",
        rating=4.8,
        review_count=74,
        image_url="/static/images/products/prd-charcoal-blazer.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="BLZ-CHR-M", size="M", color="チャコール", color_hex="#353432", stock=14),
            ProductVariant(sku="BLZ-CHR-L", size="L", color="チャコール", color_hex="#353432", stock=16),
        ],
    ),
    Product(
        id="prd-shoulder-bag",
        name="スムースレザー ミニショルダーバッグ",
        subtitle="Smooth Leather Crossbody Bag",
        gender="women",
        category="accessories",
        price_jpy=38000,
        material="カーフレザー 100%",
        description="必需品がすっきり収まるコニャックブラウンのミニショルダー。長さ調整可能なストラップ付き。",
        rating=4.8,
        review_count=69,
        image_url="/static/images/products/prd-shoulder-bag.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="SHB-CGN-F", size="FREE", color="コニャック", color_hex="#9A5B36", stock=15),
        ],
    ),
    Product(
        id="prd-alpaca-polo",
        name="ベビーアルパカ ニットポロ",
        subtitle="Baby Alpaca Skipper Knit Polo",
        gender="men",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=36000,
        material="ベビーアルパカ 78% / ウール 22%",
        description="滑らかな肌触りのベビーアルパカ混ニットポロ。Tシャツの上から羽織っても様になる襟元のバランス。",
        rating=4.8,
        review_count=84,
        image_url="/static/images/products/prd-alpaca-polo.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="ALP-BRN-M", size="M", color="シナモンブラウン", color_hex="#7D4E32", stock=14),
            ProductVariant(sku="ALP-BRN-L", size="L", color="シナモンブラウン", color_hex="#7D4E32", stock=16),
            ProductVariant(sku="ALP-SND-M", size="M", color="サンドベージュ", color_hex="#D5C3AE", stock=11),
        ],
    ),
    Product(
        id="prd-mocha-river-coat",
        name="ショールカラー ロングガウンコート",
        subtitle="Shawl Collar Wool Gown Coat",
        gender="women",
        category="outerwear",
        price_jpy=72000,
        material="ウール 90% / ナイロン 10%",
        description="深みのあるモカブラウンのショールカラーコート。共布ベルトでシルエットの調整が可能。",
        rating=4.8,
        review_count=68,
        image_url="/static/images/products/prd-mocha-river-coat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="GWN-MOC-S", size="S", color="モカブラウン", color_hex="#7B5E48", stock=12),
            ProductVariant(sku="GWN-MOC-M", size="M", color="モカブラウン", color_hex="#7B5E48", stock=15),
        ],
    ),
    Product(
        id="prd-heavy-tee",
        name="ヘビーウェイト クルーネックTシャツ",
        subtitle="Heavyweight Cotton Jersey Tee",
        gender="unisex",
        category="tops",
        price_jpy=14000,
        material="度詰めオーガニックコットン 100%",
        description="透け感がなく1枚で着られる厚手のコットンTシャツ。ニットの首元から覗かせるインナーにも最適。",
        rating=4.7,
        review_count=210,
        image_url="/static/images/products/prd-heavy-tee.png",
        svg_motif="tee",
        variants=[
            ProductVariant(sku="TEE-CHR-S", size="S", color="チャコール", color_hex="#3A3836", stock=20),
            ProductVariant(sku="TEE-CHR-M", size="M", color="チャコール", color_hex="#3A3836", stock=25),
            ProductVariant(sku="TEE-CHR-L", size="L", color="チャコール", color_hex="#3A3836", stock=20),
        ],
    ),
    Product(
        id="prd-raw-denim",
        name="13.5oz セルビッジ ストレートデニム",
        subtitle="13.5oz Selvedge Straight Denim",
        gender="unisex",
        category="bottoms",
        price_jpy=27000,
        material="岡山産セルビッジデニム（コットン 100%）",
        description="ワンウォッシュを施した深みのあるインディゴデニム。クセのないストレートシルエット。",
        rating=4.9,
        review_count=156,
        image_url="/static/images/products/prd-raw-denim.png",
        svg_motif="denim",
        variants=[
            ProductVariant(sku="DNM-IND-S", size="S", color="インディゴ", color_hex="#2E3846", stock=14),
            ProductVariant(sku="DNM-IND-M", size="M", color="インディゴ", color_hex="#2E3846", stock=18),
            ProductVariant(sku="DNM-IND-L", size="L", color="インディゴ", color_hex="#2E3846", stock=16),
        ],
    ),
    Product(
        id="prd-flight-blouson",
        name="高密度ツイル ジップブルゾン",
        subtitle="Twill Flight Zip Blouson",
        gender="unisex",
        category="jackets",
        price_jpy=44000,
        material="ナイロンツイル / ウールリブ",
        description="中綿を控えめにしたすっきりとしたシルエットのジップブルゾン。",
        rating=4.7,
        review_count=82,
        image_url="/static/images/products/prd-flight-blouson.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="FLT-CHR-S", size="S", color="スレートグレー", color_hex="#4A4B46", stock=12),
            ProductVariant(sku="FLT-CHR-M", size="M", color="スレートグレー", color_hex="#4A4B46", stock=16),
            ProductVariant(sku="FLT-CHR-L", size="L", color="スレートグレー", color_hex="#4A4B46", stock=12),
        ],
    ),
    Product(
        id="prd-penny-loafers",
        name="カーフレザー コインローファー",
        subtitle="Calfskin Penny Loafers",
        gender="men",
        category="accessories",
        price_jpy=58000,
        material="フレンチカーフ / グッドイヤーウェルト製法",
        description="デニムからスラックスまで幅広く合わせられるダークブラウンのコインローファー。",
        rating=4.9,
        review_count=63,
        image_url="/static/images/products/prd-penny-loafers.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="LFR-BRN-M", size="M", color="ダークブラウン", color_hex="#422E22", stock=12),
            ProductVariant(sku="LFR-BRN-L", size="L", color="ダークブラウン", color_hex="#422E22", stock=14),
        ],
    ),
    Product(
        id="prd-merino-crew-men",
        name="ハイゲージ メリノクルーネック",
        subtitle="Fine Merino Crewneck Sweater",
        gender="men",
        category="knitwear",
        price_jpy=25000,
        material="エクストラファインメリノウール 100%",
        description="シャツとの重ね着に適した16ゲージのハイゲージニット。ご家庭での手洗いに対応。",
        rating=4.7,
        review_count=96,
        image_url="/static/images/products/prd-merino-crew-men.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="MRM-ECR-M", size="M", color="エクリュ", color_hex="#EAE3D5", stock=18),
            ProductVariant(sku="MRM-ECR-L", size="L", color="エクリュ", color_hex="#EAE3D5", stock=20),
            ProductVariant(sku="MRM-CHR-L", size="L", color="チャコール", color_hex="#3E3C3A", stock=14),
        ],
    ),
    Product(
        id="prd-olive-trench",
        name="ウォッシュドコットン ロングコート",
        subtitle="Washed Cotton Duster Coat",
        gender="men",
        category="outerwear",
        price_jpy=66000,
        material="コットンツイル 100%",
        description="洗い加工を施したカーキオリーブのロングコート。気負わず羽織れる一重仕立て。",
        rating=4.7,
        review_count=54,
        image_url="/static/images/products/prd-olive-trench.png",
        svg_motif="trench",
        variants=[
            ProductVariant(sku="DST-OLV-M", size="M", color="オリーブカーキ", color_hex="#7C785E", stock=13),
            ProductVariant(sku="DST-OLV-L", size="L", color="オリーブカーキ", color_hex="#7C785E", stock=15),
        ],
    ),
    Product(
        id="prd-sax-poplin-shirt",
        name="ポプリン オーバーサイズシャツ",
        subtitle="Cotton Poplin Relaxed Shirt",
        gender="women",
        category="tops",
        price_jpy=23000,
        material="コットン 100%",
        description="ヒップが隠れる着丈のオーバーサイズシャツ。柔らかなサックスグレー。",
        rating=4.7,
        review_count=88,
        image_url="/static/images/products/prd-sax-poplin-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SAX-GRY-S", size="S", color="サックスグレー", color_hex="#C2C9CE", stock=14),
            ProductVariant(sku="SAX-GRY-M", size="M", color="サックスグレー", color_hex="#C2C9CE", stock=16),
        ],
    ),
    Product(
        id="prd-grey-flannel-slacks",
        name="ウールサージ テーパードスラックス",
        subtitle="Wool Serge Tapered Slacks",
        gender="men",
        category="bottoms",
        price_jpy=31000,
        material="ウール 100%",
        description="裾に向かって緩やかに細くなるテーパードスラックス。ミディアムグレー。",
        rating=4.8,
        review_count=93,
        image_url="/static/images/products/prd-grey-flannel-slacks.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="SLK-GRY-S", size="S", color="ミディアムグレー", color_hex="#7D7B78", stock=12),
            ProductVariant(sku="SLK-GRY-M", size="M", color="ミディアムグレー", color_hex="#7D7B78", stock=16),
            ProductVariant(sku="SLK-GRY-L", size="L", color="ミディアムグレー", color_hex="#7D7B78", stock=14),
        ],
    ),
    Product(
        id="prd-rider-jacket",
        name="ラムレザー シングルライダース",
        subtitle="Lambskin Single Rider Jacket",
        gender="unisex",
        category="jackets",
        price_jpy=92000,
        material="ウォッシュドラムレザー 100%",
        description="装飾を削ぎ落としたミニマルなラムレザージャケット。柔らかな革質で着始めから体に馴染みます。",
        rating=4.9,
        review_count=49,
        image_url="/static/images/products/prd-rider-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="RDR-BLK-S", size="S", color="ブラック", color_hex="#242220", stock=10),
            ProductVariant(sku="RDR-BLK-M", size="M", color="ブラック", color_hex="#242220", stock=12),
            ProductVariant(sku="RDR-BLK-L", size="L", color="ブラック", color_hex="#242220", stock=10),
        ],
    ),
    Product(
        id="prd-rib-beanie",
        name="カシミヤ リブニットキャップ",
        subtitle="Pure Cashmere Ribbed Beanie",
        gender="unisex",
        category="accessories",
        is_featured_knit=True,
        price_jpy=14000,
        material="カシミヤ 100%",
        description="締め付け感のない柔らかな被り心地のカシミヤニットキャップ。",
        rating=4.8,
        review_count=112,
        image_url="/static/images/products/prd-rib-beanie.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="BNE-OAT-F", size="FREE", color="オートミール", color_hex="#DFD3C2", stock=22),
        ],
    ),
    Product(
        id="prd-mohair-cardigan-men",
        name="シャギーモヘア カーディガン",
        subtitle="Brushed Mohair Loose Cardigan",
        gender="men",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=49000,
        material="キッドモヘア 55% / ナイロン 30% / ウール 15%",
        description="落ち着いたモスグレーの起毛モヘアカーディガン。アウター感覚で羽織れるドロップショルダー設計。",
        rating=4.8,
        review_count=73,
        image_url="/static/images/products/prd-mohair-cardigan-men.png",
        svg_motif="cardigan",
        variants=[
            ProductVariant(sku="MHM-MOS-M", size="M", color="モスグレー", color_hex="#6F7368", stock=12),
            ProductVariant(sku="MHM-MOS-L", size="L", color="モスグレー", color_hex="#6F7368", stock=15),
        ],
    ),
    Product(
        id="prd-ivory-river-coat",
        name="ダブルフェイス ノーカラーコート",
        subtitle="Double-Faced Collarless Coat",
        gender="women",
        category="outerwear",
        price_jpy=64000,
        material="ウール 88% / カシミヤ 12%",
        description="タートルネックやストールが映えるノーカラー仕様のリバーコート。柔らかなエクリュベージュ。",
        rating=4.9,
        review_count=91,
        image_url="/static/images/products/prd-ivory-river-coat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="NCL-ECR-S", size="S", color="エクリュベージュ", color_hex="#DFD2BF", stock=14),
            ProductVariant(sku="NCL-ECR-M", size="M", color="エクリュベージュ", color_hex="#DFD2BF", stock=16),
        ],
    ),
    Product(
        id="prd-terracotta-blouse",
        name="ウォッシュドシルク バンドカラーブラウス",
        subtitle="Washed Silk Band Collar Blouse",
        gender="women",
        category="tops",
        price_jpy=36000,
        material="シルク 100%",
        description="温かみのあるローズテラコッタのシルクブラウス。コートの下でも華やぐカラー。",
        rating=4.8,
        review_count=62,
        image_url="/static/images/products/prd-terracotta-blouse.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="TBL-ROS-S", size="S", color="ローズテラコッタ", color_hex="#C4836A", stock=12),
            ProductVariant(sku="TBL-ROS-M", size="M", color="ローズテラコッタ", color_hex="#C4836A", stock=14),
        ],
    ),
    Product(
        id="prd-brown-trousers",
        name="コーデュロイ 2タックトラウザーズ",
        subtitle="Fine-Wale Corduroy Wide Trousers",
        gender="men",
        category="bottoms",
        price_jpy=28000,
        material="コットンコーデュロイ 100%",
        description="上品な光沢を持つ細畝コーデュロイのワイドパンツ。温かみのあるマロンブラウン。",
        rating=4.7,
        review_count=71,
        image_url="/static/images/products/prd-brown-trousers.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="CRD-BRN-M", size="M", color="マロンブラウン", color_hex="#7D5C43", stock=14),
            ProductVariant(sku="CRD-BRN-L", size="L", color="マロンブラウン", color_hex="#7D5C43", stock=15),
        ],
    ),
    Product(
        id="prd-camel-jacket",
        name="キャメルヘア アンコンジャケット",
        subtitle="Camel Hair Unconstructed Jacket",
        gender="women",
        category="jackets",
        price_jpy=58000,
        material="キャメル 50% / ウール 50%",
        description="軽くて暖かいキャメル混のテーラードジャケット。カーディガン感覚で羽織れる裏無し仕様。",
        rating=4.8,
        review_count=58,
        image_url="/static/images/products/prd-camel-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="CMJ-CML-S", size="S", color="キャメルベージュ", color_hex="#B8926A", stock=12),
            ProductVariant(sku="CMJ-CML-M", size="M", color="キャメルベージュ", color_hex="#B8926A", stock=14),
        ],
    ),
    Product(
        id="prd-leather-belt",
        name="ブライドルレザー ドレスベルト",
        subtitle="Bridle Leather Dress Belt",
        gender="unisex",
        category="accessories",
        price_jpy=19000,
        material="英国製ブライドルレザー / 真鍮バックル",
        description="使い込むほどに艶が増すチェスナットブラウンのレザーベルト。30mm幅。",
        rating=4.8,
        review_count=94,
        image_url="/static/images/products/prd-leather-belt.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BLT-BRN-M", size="M", color="チェスナット", color_hex="#6E4328", stock=16),
            ProductVariant(sku="BLT-BRN-L", size="L", color="チェスナット", color_hex="#6E4328", stock=16),
        ],
    ),
    Product(
        id="prd-cashmere-turtle-men",
        name="カシミヤ ミドルゲージタートル",
        subtitle="Cashmere Middle-Gauge Turtleneck",
        gender="men",
        category="knitwear",
        price_jpy=58000,
        material="カシミヤ 100%",
        description="ジャケットのインナーにも合わせやすいチャコールグレーのカシミヤタートルネック。",
        rating=4.9,
        review_count=64,
        image_url="/static/images/products/prd-cashmere-turtle-men.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CTM-CHR-M", size="M", color="チャコール", color_hex="#3B3937", stock=12),
            ProductVariant(sku="CTM-CHR-L", size="L", color="チャコール", color_hex="#3B3937", stock=14),
        ],
    ),
    Product(
        id="prd-navy-overcoat",
        name="メルトン ステンカラーオーバーコート",
        subtitle="Wool Melton Soutien Collar Coat",
        gender="men",
        category="outerwear",
        price_jpy=78000,
        material="スーパー100s ウールメルトン 100%",
        description="オン・オフ兼用で着用できるダークブラウン〜チャコール系のステンカラーコート。",
        rating=4.8,
        review_count=61,
        image_url="/static/images/products/prd-navy-overcoat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="STN-DBR-M", size="M", color="ダークブラウン", color_hex="#4A3F37", stock=12),
            ProductVariant(sku="STN-DBR-L", size="L", color="ダークブラウン", color_hex="#4A3F37", stock=14),
        ],
    ),
    Product(
        id="prd-oatmeal-tee",
        name="スーピマコットン ルーズTシャツ",
        subtitle="Supima Cotton Relaxed Tee",
        gender="unisex",
        category="tops",
        price_jpy=15000,
        material="スーピマコットン 100%",
        description="微光沢のあるスーピマコットンを使用したリラックスTシャツ。ウォームグレー。",
        rating=4.6,
        review_count=125,
        image_url="/static/images/products/prd-oatmeal-tee.png",
        svg_motif="tee",
        variants=[
            ProductVariant(sku="OTE-WGR-S", size="S", color="ウォームグレー", color_hex="#8C847A", stock=18),
            ProductVariant(sku="OTE-WGR-M", size="M", color="ウォームグレー", color_hex="#8C847A", stock=22),
            ProductVariant(sku="OTE-WGR-L", size="L", color="ウォームグレー", color_hex="#8C847A", stock=16),
        ],
    ),
    Product(
        id="prd-olive-chino",
        name="バックサテン ベイカーパンツ",
        subtitle="Back Satin Fatigue Trousers",
        gender="unisex",
        category="bottoms",
        price_jpy=25000,
        material="コットンバックサテン 100%",
        description="穿き込むほどに風合いが増すセージグリーンのベイカーパンツ。",
        rating=4.7,
        review_count=84,
        image_url="/static/images/products/prd-olive-chino.png",
        svg_motif="denim",
        variants=[
            ProductVariant(sku="FTG-OLV-S", size="S", color="セージグリーン", color_hex="#858870", stock=14),
            ProductVariant(sku="FTG-OLV-M", size="M", color="セージグリーン", color_hex="#858870", stock=16),
            ProductVariant(sku="FTG-OLV-L", size="L", color="セージグリーン", color_hex="#858870", stock=12),
        ],
    ),
    Product(
        id="prd-suede-safari",
        name="スエード シャツブルゾン",
        subtitle="Goat Suede Shirt Blouson",
        gender="men",
        category="jackets",
        price_jpy=86000,
        material="ゴートスエード 100%",
        description="落ち着いたタバコブラウンのスエードブルゾン。ニットやシャツの上に軽く羽織れる仕立て。",
        rating=4.8,
        review_count=44,
        image_url="/static/images/products/prd-suede-safari.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="SDS-TBC-M", size="M", color="タバコブラウン", color_hex="#7A5238", stock=11),
            ProductVariant(sku="SDS-TBC-L", size="L", color="タバコブラウン", color_hex="#7A5238", stock=12),
        ],
    ),
    Product(
        id="prd-black-tote",
        name="ボックスカーフ 縦型トートバッグ",
        subtitle="Box Calf Vertical Tote Bag",
        gender="unisex",
        category="accessories",
        price_jpy=49000,
        material="ボックスカーフ 100%",
        description="端正な佇まいのブラックレザートート。ビジネスシーンにも適した自立設計。",
        rating=4.8,
        review_count=57,
        image_url="/static/images/products/prd-black-tote.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BTB-BLK-F", size="FREE", color="チャコールブラック", color_hex="#2B2927", stock=14),
        ],
    ),
    Product(
        id="prd-cotton-cardigan",
        name="コットンカシミヤ Vネックカーディガン",
        subtitle="Cotton Cashmere V-Neck Cardigan",
        gender="women",
        category="knitwear",
        price_jpy=29000,
        material="オーガニックコットン 85% / カシミヤ 15%",
        description="秋口から春先まで3シーズン着用できるコットンカシミヤ混のVネックカーディガン。",
        rating=4.7,
        review_count=112,
        image_url="/static/images/products/prd-cotton-cardigan.png",
        svg_motif="cardigan",
        variants=[
            ProductVariant(sku="CCD-OLV-S", size="S", color="セージブラウン", color_hex="#8A7960", stock=14),
            ProductVariant(sku="CCD-OLV-M", size="M", color="セージブラウン", color_hex="#8A7960", stock=18),
        ],
    ),
    Product(
        id="prd-chambray-shirt",
        name="コットンリネン ワークシャツ",
        subtitle="Cotton Linen Chambray Shirt",
        gender="men",
        category="tops",
        price_jpy=24000,
        material="コットン 75% / リネン 25%",
        description="通気性と柔らかな風合いを兼ね備えたベージュシャンブレーシャツ。",
        rating=4.7,
        review_count=79,
        image_url="/static/images/products/prd-chambray-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="CHB-BGE-M", size="M", color="ベージュシャンブレー", color_hex="#CDBBA4", stock=15),
            ProductVariant(sku="CHB-BGE-L", size="L", color="ベージュシャンブレー", color_hex="#CDBBA4", stock=15),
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
