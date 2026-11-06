"""カート金額試算・クーポン割引・ロイヤリティポイント計算エンジン。

SRE デモの 2 つのシナリオを本モジュールに実装している。

Scenario 1 (Deploy Regression / HTTP 500):
    ``faults.coupon_bug_enabled`` が ON のとき、クーポン適用時の割引上限チェックで
    ``ZeroDivisionError`` が発生する。呼び出し元 (main.py) がスタックトレース付き ERROR ログ
    ``pricing_calculation_failed`` を出力し HTTP 500 を返す。

Scenario 3 (Observability Gap / Silent Failure):
    :func:`compute_loyalty_points` は ``faults.silent_loyalty_bug`` が ON のとき、
    キャンペーン倍率テーブルの参照で ``KeyError`` を送出するが、``except Exception: return 0``
    がログを一切出さずに 0 ポイントへ握り潰す。HTTP は 200、エラー率は 0% のまま、
    顧客には「ポイントが付かない」という実害だけが残る。
"""

from shop_common.faults import Faults
from shop_common.models import (
    COUPONS,
    TIER_POINT_RATES,
    CartItem,
    MemberTier,
    Product,
    QuoteBreakdown,
    QuoteLineItem,
    get_product,
    get_variant,
)

SHIPPING_FREE_THRESHOLD_JPY = 30000
STANDARD_SHIPPING_JPY = 800
TAX_RATE = 0.10

# シーズンキャンペーンのボーナス倍率。VIP のキーが "vip" ではなく "vip_tier" になっており、
# silent_loyalty_bug が ON のときだけ参照されて KeyError を誘発する。
_CAMPAIGN_BONUS_MULTIPLIERS: dict[str, int] = {
    "regular": 1,
    "silver": 1,
    "gold": 1,
    "vip_tier": 2,
}


class PricingValidationError(ValueError):
    """在庫不足・不正な SKU・不正なクーポン等の入力検証エラー（HTTP 400）。"""


def compute_loyalty_points(
    net_merchandise_jpy: int, member_tier: MemberTier, faults: Faults
) -> int:
    """税抜きの実質商品支払額と会員ランクから獲得予定ポイントを算出する。

    Scenario 3 の注意点: ``except Exception`` が例外を無ログで握り潰すため、
    ``_CAMPAIGN_BONUS_MULTIPLIERS`` のキー欠落は観測できないまま 0 pt を返す。
    """
    if net_merchandise_jpy <= 0:
        return 0
    try:
        base_rate = TIER_POINT_RATES[member_tier]
        bonus_multiplier = (
            _CAMPAIGN_BONUS_MULTIPLIERS[member_tier] if faults.silent_loyalty_bug else 1
        )
        return int(net_merchandise_jpy * base_rate * bonus_multiplier)
    except Exception:
        # Scenario 3: ログを残さずに 0 を返すアンチパターン（意図的）
        return 0


def _compute_coupon_discount(
    subtotal_jpy: int,
    total_quantity: int,
    coupon_code: str,
    member_tier: MemberTier,
    faults: Faults,
) -> tuple[str, str, int]:
    """クーポンを検証し ``(正規化コード, ラベル, 割引額)`` を返す。"""
    normalized = coupon_code.strip().upper()
    if not normalized:
        return "", "", 0

    coupon_meta = COUPONS.get(normalized)
    if coupon_meta is None:
        raise PricingValidationError(f"無効なクーポンコードです: {normalized}")
    if normalized == "VIP20" and member_tier != "vip":
        raise PricingValidationError("クーポン VIP20 は VIP 会員限定です。")
    if normalized == "BUNDLE30" and total_quantity < 2:
        raise PricingValidationError("クーポン BUNDLE30 は 2 点以上のご注文から適用できます。")

    rate_pct = int(coupon_meta["rate_pct"])
    label = str(coupon_meta["label"])

    discount_jpy = (subtotal_jpy * rate_pct) // 100
    discount_jpy = _apply_discount_cap(subtotal_jpy, discount_jpy, faults)
    return normalized, label, discount_jpy


def _apply_discount_cap(subtotal_jpy: int, discount_jpy: int, faults: Faults) -> int:
    """割引額が上限を超えないよう正規化する。

    Scenario 1 のデプロイ回帰: 上限と下限の両方を ``subtotal_jpy`` で初期化するリファクタ漏れにより、
    正規化の分母 ``cap - floor`` が 0 になり ``ZeroDivisionError`` が発生する。
    """
    if not faults.coupon_bug_enabled:
        return min(discount_jpy, subtotal_jpy)
    discount_floor = subtotal_jpy
    discount_cap = subtotal_jpy
    ratio = (discount_jpy * 100) // (discount_cap - discount_floor)
    return min(discount_jpy, subtotal_jpy * ratio // 100)


def calculate_order_pricing(
    items: list[CartItem],
    member_tier: MemberTier,
    coupon_code: str,
    points_to_use: int,
    faults: Faults,
    stock_lookup: dict[str, int] | None = None,
) -> QuoteBreakdown:
    """カート明細・会員ランク・クーポン・利用ポイントから請求内訳と獲得ポイントを計算する。

    ``stock_lookup`` には SKU ごとの現在在庫を渡す（省略時はカタログの初期在庫）。
    """
    line_items: list[QuoteLineItem] = []
    subtotal_jpy = 0
    total_quantity = 0

    for cart_item in items:
        product: Product | None = get_product(cart_item.product_id)
        if product is None:
            raise PricingValidationError(f"存在しない商品 ID です: {cart_item.product_id}")
        variant = get_variant(product, cart_item.sku)
        if variant is None:
            raise PricingValidationError(f"商品 {product.id} に存在しない SKU です: {cart_item.sku}")
        stock = stock_lookup.get(variant.sku, variant.stock) if stock_lookup else variant.stock
        if stock < cart_item.quantity:
            raise PricingValidationError(
                f"{product.name}（{variant.color} / {variant.size}）の在庫が不足しています（残り {stock} 点）。"
            )
        line_total = product.price_jpy * cart_item.quantity
        subtotal_jpy += line_total
        total_quantity += cart_item.quantity
        line_items.append(
            QuoteLineItem(
                product_id=product.id,
                product_name=product.name,
                sku=variant.sku,
                size=variant.size,
                color=variant.color,
                unit_price_jpy=product.price_jpy,
                quantity=cart_item.quantity,
                line_total_jpy=line_total,
            )
        )

    applied_code, applied_label, coupon_discount_jpy = _compute_coupon_discount(
        subtotal_jpy, total_quantity, coupon_code, member_tier, faults
    )
    after_coupon_jpy = max(0, subtotal_jpy - coupon_discount_jpy)
    applied_points = min(max(0, points_to_use), after_coupon_jpy)
    net_merchandise_jpy = after_coupon_jpy - applied_points

    shipping_jpy = 0 if net_merchandise_jpy >= SHIPPING_FREE_THRESHOLD_JPY else STANDARD_SHIPPING_JPY
    tax_jpy = int(net_merchandise_jpy * TAX_RATE)
    total_jpy = net_merchandise_jpy + tax_jpy + shipping_jpy
    earned_points = compute_loyalty_points(net_merchandise_jpy, member_tier, faults)

    return QuoteBreakdown(
        line_items=line_items,
        subtotal_jpy=subtotal_jpy,
        coupon_code=applied_code,
        applied_coupon_label=applied_label,
        coupon_discount_jpy=coupon_discount_jpy,
        points_used=applied_points,
        shipping_jpy=shipping_jpy,
        tax_jpy=tax_jpy,
        total_jpy=total_jpy,
        earned_points=earned_points,
        member_tier=member_tier,
    )
