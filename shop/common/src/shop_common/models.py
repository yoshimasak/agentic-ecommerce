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
    # --- おすすめニット（WOMEN / MEN / UNISEX） ---
    Product(
        id="prd-merino-knit",
        name="エクストラファイン メリノウール リブニット",
        subtitle="Merino Wool Ribbed Crewneck Knit",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=24000,
        material="エクストラファインメリノウール 100%",
        description="しっとりとした肌触りの極細メリノウールで編み立てたクルーネックニット。1枚でもコートのインナーにも使いやすい程よいゆとりのシルエットです。",
        badge="おすすめニット",
        rating=4.8,
        review_count=214,
        image_url="/static/images/products/prd-merino-knit.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="KNIT-IVR-S", size="S", color="ウォームアイボリー", color_hex="#EFEAD8", stock=15),
            ProductVariant(sku="KNIT-IVR-M", size="M", color="ウォームアイボリー", color_hex="#EFEAD8", stock=20),
            ProductVariant(sku="KNIT-NVY-M", size="M", color="キャメルベージュ", color_hex="#C69C72", stock=14),
            ProductVariant(sku="KNIT-NVY-L", size="L", color="キャメルベージュ", color_hex="#C69C72", stock=9),
        ],
    ),
    Product(
        id="prd-mohair-cardigan",
        name="ブラッシュド キッドモヘア ローゲージカーディガン",
        subtitle="Brushed Kid Mohair V-Neck Cardigan",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=48000,
        material="キッドモヘア 55% / ナイロン 30% / ウール 15%",
        description="ふんわりと空気を含む南アフリカ産キッドモヘアを起毛させたVネックカーディガン。暖かみのあるテラコッタアンバーが顔周りを明るく見せます。",
        badge="おすすめニット",
        rating=4.9,
        review_count=93,
        image_url="/static/images/products/prd-mohair-cardigan.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="MHR-TRC-S", size="S", color="テラコッタアンバー", color_hex="#B86B43", stock=8),
            ProductVariant(sku="MHR-TRC-M", size="M", color="テラコッタアンバー", color_hex="#B86B43", stock=12),
            ProductVariant(sku="MHR-OAT-M", size="M", color="オートミール", color_hex="#DFD5C5", stock=10),
        ],
    ),
    Product(
        id="prd-cashmere-turtle",
        name="ピュアカシミヤ リラックス タートルネックニット",
        subtitle="Pure Cashmere Relaxed Turtleneck",
        gender="women",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=56000,
        material="内モンゴル産 ホワイトカシミヤ 100%",
        description="首元を優しく包み込む柔らかな折り返しタートルネック。軽くて保温性に優れたピュアカシミヤを贅沢に使った冬の人気定番アイテムです。",
        badge="おすすめニット",
        rating=4.9,
        review_count=67,
        image_url="/static/images/products/prd-cashmere-turtle.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CSH-CML-S", size="S", color="ソフトキャメル", color_hex="#C8A27A", stock=7),
            ProductVariant(sku="CSH-CML-M", size="M", color="ソフトキャメル", color_hex="#C8A27A", stock=10),
            ProductVariant(sku="CSH-MLK-M", size="M", color="ミルクベージュ", color_hex="#E8DFD1", stock=8),
        ],
    ),
    Product(
        id="prd-cable-knit",
        name="アラン編み シェットランドウール クルーネックニット",
        subtitle="Shetland Wool Aran Cable Crewneck",
        gender="men",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=34000,
        material="英国羊毛 シェットランドウール 100%",
        description="立体感のある伝統的なケーブル編みを、現代的なリラックスフィットで仕上げたメンズニット。ふっくらとしたオートミールカラーが優しい印象です。",
        badge="おすすめニット",
        rating=4.8,
        review_count=118,
        image_url="/static/images/products/prd-cable-knit.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="CBL-OAT-M", size="M", color="オートミール", color_hex="#E2D9C8", stock=14),
            ProductVariant(sku="CBL-OAT-L", size="L", color="オートミール", color_hex="#E2D9C8", stock=11),
            ProductVariant(sku="CBL-MCH-L", size="L", color="ヘザーモカ", color_hex="#7A6251", stock=8),
        ],
    ),
    Product(
        id="prd-alpaca-polo",
        name="ベビーアルパカ スキッパーニットポロ",
        subtitle="Baby Alpaca Knitted Long-Sleeve Polo",
        gender="men",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=36000,
        material="ペルー産 ベビーアルパカ 78% / ウール 22%",
        description="滑らかな落ち感とぬくもりを備えたベビーアルパカのニットポロ。白Tシャツやシャツとのレイヤードが映えるシナモンブラウン。",
        badge="おすすめニット",
        rating=4.8,
        review_count=76,
        image_url="/static/images/products/prd-alpaca-polo.png",
        svg_motif="knit",
        variants=[
            ProductVariant(sku="ALP-CNM-M", size="M", color="シナモンブラウン", color_hex="#8E593C", stock=9),
            ProductVariant(sku="ALP-CNM-L", size="L", color="シナモンブラウン", color_hex="#8E593C", stock=8),
            ProductVariant(sku="ALP-SND-M", size="M", color="サンドベージュ", color_hex="#D5C4AE", stock=11),
        ],
    ),
    Product(
        id="prd-cashmere-stole",
        name="ピュアカシミヤ 大判フリンジストール",
        subtitle="100% Cashmere Oversized Fringe Stole",
        gender="unisex",
        category="knitwear",
        is_featured_knit=True,
        price_jpy=28000,
        material="カシミヤ 100%（200cm × 70cm）",
        description="男女問わず使える大判サイズのカシミヤストール。肩から羽織っても首元に巻いても、ふんわりと優しい暖かさが続きます。",
        badge="ギフト人気",
        rating=4.8,
        review_count=119,
        image_url="/static/images/products/prd-cashmere-stole.png",
        svg_motif="scarf",
        variants=[
            ProductVariant(sku="SCF-BEG-F", size="FREE", color="ヘザーベージュ", color_hex="#CBBBA4", stock=15),
            ProductVariant(sku="SCF-CML-F", size="FREE", color="ウォームキャメル", color_hex="#B58963", stock=12),
        ],
    ),
    # --- アウター & ジャケット ---
    Product(
        id="prd-wool-overcoat",
        name="ダブルフェイス カシミヤブレンド リバーコート",
        subtitle="Double-Faced Wool Cashmere River Coat",
        gender="women",
        category="outerwear",
        price_jpy=68000,
        material="バージンウール 85% / カシミヤ 15%",
        description="裏地のないリバー仕立てならではの軽やかさと暖かさを両立したロングコート。共布ベルトでウエストを絞っても、前を開けてさらりと羽織っても上品に決まります。",
        badge="人気モデル",
        rating=4.9,
        review_count=128,
        image_url="/static/images/products/prd-wool-overcoat.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="COAT-CML-S", size="S", color="ウォームキャメル", color_hex="#B88E65", stock=6),
            ProductVariant(sku="COAT-CML-M", size="M", color="ウォームキャメル", color_hex="#B88E65", stock=12),
            ProductVariant(sku="COAT-TAU-M", size="M", color="グレージュ", color_hex="#B7AC9E", stock=8),
            ProductVariant(sku="COAT-CHC-L", size="L", color="エスプレッソ", color_hex="#3F322A", stock=5),
        ],
    ),
    Product(
        id="prd-tech-trench",
        name="コットンギャバジン オーバーサイズ トレンチコート",
        subtitle="Cotton Gabardine Relaxed Trench Coat",
        gender="men",
        category="outerwear",
        price_jpy=84000,
        material="高密度先染めコットンギャバジン 100%（撥水仕上げ）",
        description="厚手のニットの上からでもゆったり羽織れるラグランスリーブのトレンチコート。柔らかなウォームベージュの色合いが秋冬の装いに馴染みます。",
        badge="新作",
        rating=4.8,
        review_count=64,
        image_url="/static/images/products/prd-tech-trench.png",
        svg_motif="coat",
        variants=[
            ProductVariant(sku="TRN-BEG-S", size="S", color="ウォームベージュ", color_hex="#CBB799", stock=7),
            ProductVariant(sku="TRN-BEG-M", size="M", color="ウォームベージュ", color_hex="#CBB799", stock=11),
            ProductVariant(sku="TRN-BEG-L", size="L", color="ウォームベージュ", color_hex="#CBB799", stock=6),
        ],
    ),
    Product(
        id="prd-tailored-jacket",
        name="フランネルウール ソフトテーラードジャケット",
        subtitle="Brushed Wool Flannel Unconstructed Jacket",
        gender="men",
        category="jackets",
        price_jpy=52000,
        material="Super 120's ウールフランネル 100%",
        description="肩パッドを省いたアンコン仕立てで、カーディガンのように軽く羽織れるフランネルジャケット。タートルネックニットとの相性も抜群です。",
        badge="定番",
        rating=4.7,
        review_count=86,
        image_url="/static/images/products/prd-tailored-jacket.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="JKT-MCH-M", size="M", color="モカブラウン", color_hex="#685142", stock=10),
            ProductVariant(sku="JKT-MCH-L", size="L", color="モカブラウン", color_hex="#685142", stock=7),
            ProductVariant(sku="JKT-OAT-M", size="M", color="ヘザーベージュ", color_hex="#C7B9A5", stock=6),
        ],
    ),
    Product(
        id="prd-leather-biker",
        name="シアリングカラー スエードショートブルゾン",
        subtitle="Suede Blouson with Shearling Collar",
        gender="women",
        category="jackets",
        price_jpy=98000,
        material="イタリアンスエードレザー / ボア襟（取り外し可）",
        description="きめ細やかなコニャックブラウンのスエードに、暖かなボアカラーを合わせたショートブルゾン。ワイドパンツやロングスカートとバランス良く着こなせます。",
        badge="新作",
        rating=4.9,
        review_count=49,
        image_url="/static/images/products/prd-leather-biker.png",
        svg_motif="jacket",
        variants=[
            ProductVariant(sku="BKR-CGN-S", size="S", color="コニャックブラウン", color_hex="#9A5B38", stock=5),
            ProductVariant(sku="BKR-CGN-M", size="M", color="コニャックブラウン", color_hex="#9A5B38", stock=7),
            ProductVariant(sku="BKR-SND-M", size="M", color="サンドスエード", color_hex="#C9B296", stock=4),
        ],
    ),
    # --- トップス & シャツ ---
    Product(
        id="prd-broadcloth-shirt",
        name="オーガニックポプリン リラックスシャツ",
        subtitle="Organic Cotton Poplin Relaxed Shirt",
        gender="men",
        category="tops",
        price_jpy=21000,
        material="オーガニックコットン 100%",
        description="洗いざらしのような柔らかな風合いを持たせたコットンポプリンシャツ。ニットやカーディガンの下に重ねてもごわつかない快適な着心地です。",
        badge="定番",
        rating=4.6,
        review_count=95,
        image_url="/static/images/products/prd-broadcloth-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SHT-WHT-M", size="M", color="ウォームエクリュ", color_hex="#F4EFE6", stock=22),
            ProductVariant(sku="SHT-WHT-L", size="L", color="ウォームエクリュ", color_hex="#F4EFE6", stock=16),
            ProductVariant(sku="SHT-BEG-M", size="M", color="サンドベージュ", color_hex="#D9CBB8", stock=12),
        ],
    ),
    Product(
        id="prd-silk-shirt",
        name="ウォッシュドシルク ギャザーブラウス",
        subtitle="Washed Silk Soft Gather Blouse",
        gender="women",
        category="tops",
        price_jpy=38000,
        material="ウォッシュドマルベリーシルク 100%",
        description="ほんのりマットな光沢ととろみのある肌触りが魅力のシルクブラウス。柔らかなアプリコットベージュがニットカーディガンとの重ね着を上品に彩ります。",
        badge="新作",
        rating=4.8,
        review_count=58,
        image_url="/static/images/products/prd-silk-shirt.png",
        svg_motif="shirt",
        variants=[
            ProductVariant(sku="SLK-APR-S", size="S", color="アプリコットベージュ", color_hex="#E2C3AC", stock=9),
            ProductVariant(sku="SLK-APR-M", size="M", color="アプリコットベージュ", color_hex="#E2C3AC", stock=11),
            ProductVariant(sku="SLK-IVR-M", size="M", color="アイボリー", color_hex="#F3EEE4", stock=8),
        ],
    ),
    # --- ボトムス ---
    Product(
        id="prd-wide-trousers",
        name="ツープリーツ ウールフランネル ワイドトラウザーズ",
        subtitle="Two-Pleat Wool Flannel Wide Trousers",
        gender="women",
        category="bottoms",
        price_jpy=29000,
        material="バージンウール 98% / ポリウレタン 2%",
        description="暖かみのあるウールフランネルを使用した2タックワイドパンツ。ウエスト後ろはゴム仕様で、きちんとした見た目と楽な穿き心地を兼ね備えています。",
        badge="ベストセラー",
        rating=4.8,
        review_count=163,
        image_url="/static/images/products/prd-wide-trousers.png",
        svg_motif="trousers",
        variants=[
            ProductVariant(sku="TRS-GRY-S", size="S", color="オートミールベージュ", color_hex="#D6C9B6", stock=11),
            ProductVariant(sku="TRS-GRY-M", size="M", color="オートミールベージュ", color_hex="#D6C9B6", stock=18),
            ProductVariant(sku="TRS-GRY-L", size="L", color="ウォームグレージュ", color_hex="#9E9284", stock=9),
        ],
    ),
    Product(
        id="prd-selvedge-denim",
        name="オーガニックコットン ワイドチノトラウザーズ",
        subtitle="Organic Cotton Twill Wide Chino Trousers",
        gender="men",
        category="bottoms",
        price_jpy=28000,
        material="オーガニックコットンツイル 100%",
        description="しっかりとした厚みがありながら柔らかく履き馴染むワイドチノ。ローゲージのケーブルニットやフランネルジャケットと相性の良いウォームカーキ。",
        badge="定番",
        rating=4.9,
        review_count=142,
        image_url="/static/images/products/prd-selvedge-denim.png",
        svg_motif="denim",
        variants=[
            ProductVariant(sku="CHN-KHK-S", size="S", color="ウォームカーキ", color_hex="#B59F82", stock=8),
            ProductVariant(sku="CHN-KHK-M", size="M", color="ウォームカーキ", color_hex="#B59F82", stock=14),
            ProductVariant(sku="CHN-KHK-L", size="L", color="ウォームカーキ", color_hex="#B59F82", stock=10),
        ],
    ),
    # --- バッグ & シューズ ---
    Product(
        id="prd-leather-tote",
        name="フルグレインレザー ソフトトートバッグ",
        subtitle="Full-Grain Leather Everyday Soft Tote",
        gender="unisex",
        category="accessories",
        price_jpy=46000,
        material="イタリアン フルグレインカウレザー 100%",
        description="しなやかなアンバーブラウンのシボ革で仕立てたデイリートート。A4書類や14インチPCがすっきり収まり、オン・オフ問わず活躍します。",
        badge="人気",
        rating=4.9,
        review_count=74,
        image_url="/static/images/products/prd-leather-tote.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BAG-AMB-F", size="FREE", color="アンバーブラウン", color_hex="#8C5332", stock=7),
            ProductVariant(sku="BAG-TAU-F", size="FREE", color="ウォームトープ", color_hex="#9F8E7C", stock=4),
        ],
    ),
    Product(
        id="prd-chelsea-boots",
        name="スエードカーフ サイドゴアブーツ",
        subtitle="Suede Calfskin Chelsea Boots",
        gender="unisex",
        category="accessories",
        price_jpy=64000,
        material="撥水イタリアンスエード / クレープ風ラバーソール",
        description="柔らかな足当たりと返りの良いソールで歩きやすいスエードサイドゴアブーツ。深みのあるエスプレッソブラウンが足元を優しく引き締めます。",
        badge="新作",
        rating=4.9,
        review_count=88,
        image_url="/static/images/products/prd-chelsea-boots.png",
        svg_motif="bag",
        variants=[
            ProductVariant(sku="BTS-ESP-S", size="S", color="エスプレッソブラウン", color_hex="#4F3829", stock=5),
            ProductVariant(sku="BTS-ESP-M", size="M", color="エスプレッソブラウン", color_hex="#4F3829", stock=9),
            ProductVariant(sku="BTS-ESP-L", size="L", color="エスプレッソブラウン", color_hex="#4F3829", stock=6),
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
