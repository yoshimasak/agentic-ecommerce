# -*- coding: utf-8 -*-
"""Ground truth for multi_repo (source of record).

Three repos ingested side by side, each a peer of the others: shared
(distribution iryo-shared), web and api. Case files are fixture-relative;
CROSS_REPO_EDGES use "<repo>:<repo-relative path>:<qualname>" and are the
exact set crossref must produce (spec §7.3, §8.4).
"""

REPOS = [{"name": "shared", "dir": "shared"}, {"name": "web", "dir": "web"}]
WEB = "web-demo"
API = "api-demo"

MONEY = "shared/src/iryo_shared/money.py"
LOG = "shared/src/iryo_shared/log.py"
CONTRACTS = "shared/src/iryo_shared/contracts.py"


def target(fq, kind, file, dist="iryo-shared"):
    return {"fq": fq, "distribution": dist, "kind": kind, "file": file, "repo": file.split("/", 1)[0]}


def peer(*targets, runtime=()):
    return {"status": "external", "targets": list(targets), "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": list(runtime), "external": {"dist": "iryo-shared"}}


def resolved(*targets):
    return {"status": "resolved", "targets": list(targets), "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def ambiguous(*candidates):
    return {"status": "ambiguous", "targets": [], "candidates": list(candidates), "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def external(dist):
    return {"status": "external", "targets": [], "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": [], "external": {"dist": dist}}


def plain(status):
    return {"status": status, "targets": [], "candidates": [], "static_target": None,
            "syntactic_target": None, "runtime_targets": []}


def case(cid, file, snippet, token, kind, expect, why, entry=WEB):
    return {"id": cid, "category": cid.split("-")[0], "file": file, "snippet": snippet, "token": token,
            "occurrence": 1, "site_kind": kind, "expect": expect, "why": why, "entry": entry}


W = "web/src/web_app/"
A = "api/service/src/api_service/"

CASES: list[dict] = []
DECL_PINS: list[dict] = []
CROSS_REPO_EDGES: list[dict] = []

# ── shared and web ──────────────────────────────────────────────────────────
CASES += [
    case("XRP-001", W + "orders.py", "from iryo_shared.money import Price, money_round", "money", "import",
         peer(target("iryo_shared.money", "module", MONEY)),
         "宣言した依存 iryo-shared を持つピアのモジュール。CrossRepoRef import (<module> から)"),
    case("XRP-002", W + "orders.py", "from iryo_shared.log import Logger", "log", "import",
         peer(target("iryo_shared.log", "module", LOG)), "二つ目の import 文。別の CrossRepoRef import"),
    case("XRP-003", W + "orders.py", 'self.logger = Logger("注文")', "Logger", "call",
         peer(target("iryo_shared.log.Logger", "class", LOG),
              runtime=[target("iryo_shared.log.Logger.__init__", "method", LOG)]),
         "ピアのクラスのコンストラクタはクラスを記録する (CrossRepoRef new)。実行時に走る __init__ は辿らない"),
    case("XRP-004", W + "orders.py", "base = Price(base_yen)", "Price", "call",
         peer(target("iryo_shared.money.Price", "class", MONEY),
              runtime=[target("iryo_shared.money.Price.__init__", "method", MONEY)]),
         "CrossRepoRef new。呼び出し元のクラスは OrderService"),
    case("XRP-005", W + "orders.py", "summed = base.add(tax)", "add", "call",
         peer(target("iryo_shared.money.Price.add", "method", MONEY)), "CrossRepoCalls"),
    case("XRP-006", W + "orders.py", 'self.logger.info("合計 " + str(summed.amount()))', "info", "call",
         peer(target("iryo_shared.log.Logger.info", "method", LOG)),
         "__init__ で代入した属性の型から解決する。同名の web の Logger.info ではない"),
    case("XRP-007", W + "orders.py", 'self.logger.info("合計 " + str(summed.amount()))', "amount", "call",
         peer(target("iryo_shared.money.Price.amount", "method", MONEY)), "メソッドの戻り値型 Price を経由"),
    case("XRP-008", W + "orders.py", "return money_round(summed.amount())", "money_round", "call",
         peer(target("iryo_shared.money.money_round", "method", MONEY)), "モジュール関数への CrossRepoCalls"),
    case("XRP-009", W + "clock.py", "class SystemClock(Clock):", "Clock", "base",
         peer(target("iryo_shared.contracts.Clock", "class", CONTRACTS)), "CrossRepoRef extends"),
    case("XRP-010", W + "clock.py", "from iryo_shared.contracts import Clock", "contracts", "import",
         peer(target("iryo_shared.contracts", "module", CONTRACTS)), "CrossRepoRef import"),
    case("NEG-002", W + "checks.py", "str(calendar.isleap(2028))", "isleap", "call",
         external("stdlib"),
         "ピアの calendar パッケージは標準ライブラリと同名なので隠れる。CPython は標準ライブラリを先に見つける"),
    case("NEG-003", W + "checks.py", 'str(yaml.safe_load("a: 1"))', "safe_load", "call",
         ambiguous(target("yaml.safe_load", "method", "shared/src/yaml/__init__.py")),
         "ピアの yaml は第三者パッケージ PyYAML (インストール済み、またはバンドルされたスタブ) と重複する。"
         "隠され、どこで使っても曖昧 (G5)。実行時はインストール順で決まる"),
    case("NEG-004", W + "checks.py", 'six.ensure_text(b"web")', "ensure_text", "call",
         external("six"), "どのリポジトリも所有しない第三者パッケージ。crossref は所有者なしとして落とす"),
    case("NEG-005", W + "checks.py", 'banner("注文")', "banner", "call",
         ambiguous(target("textkit.format.banner", "method", "web/src/textkit/format.py", "iryo-web"),
                   target("textkit.format.banner", "method", "shared/src/textkit/format.py")),
         "同じモジュールパス textkit.format が web 自身とピアの両方にある。重複なので曖昧"),
    case("NEG-006", W + "support.py", "self.logger.info(text)", "info", "call",
         resolved(target("web_app.support.Logger.info", "method", W + "support.py", "iryo-web")),
         "単純名が同じ Logger.info でも web のローカルクラス。名前で結合しない"),
]
DECL_PINS += [
    {"fq": "iryo_shared.money.Price", "kind": "class", "file": MONEY},
    {"fq": "web_app.orders.OrderService.total", "kind": "method", "file": W + "orders.py"},
]
CROSS_REPO_EDGES += [
    {"table": "CrossRepoRef", "kind": "import", "source": "web:src/web_app/orders.py:<module>",
     "target": "shared:src/iryo_shared/money.py:<module>"},
    {"table": "CrossRepoRef", "kind": "import", "source": "web:src/web_app/orders.py:<module>",
     "target": "shared:src/iryo_shared/log.py:<module>"},
    {"table": "CrossRepoRef", "kind": "new", "source": "web:src/web_app/orders.py:OrderService",
     "target": "shared:src/iryo_shared/log.py:Logger"},
    {"table": "CrossRepoRef", "kind": "new", "source": "web:src/web_app/orders.py:OrderService",
     "target": "shared:src/iryo_shared/money.py:Price"},
    {"table": "CrossRepoCalls", "kind": None, "source": "web:src/web_app/orders.py:OrderService.total",
     "target": "shared:src/iryo_shared/money.py:Price.add"},
    {"table": "CrossRepoCalls", "kind": None, "source": "web:src/web_app/orders.py:OrderService.total",
     "target": "shared:src/iryo_shared/money.py:Price.amount"},
    {"table": "CrossRepoCalls", "kind": None, "source": "web:src/web_app/orders.py:OrderService.total",
     "target": "shared:src/iryo_shared/money.py:money_round"},
    {"table": "CrossRepoCalls", "kind": None, "source": "web:src/web_app/orders.py:OrderService.total",
     "target": "shared:src/iryo_shared/log.py:Logger.info"},
    {"table": "CrossRepoRef", "kind": "import", "source": "web:src/web_app/clock.py:<module>",
     "target": "shared:src/iryo_shared/contracts.py:<module>"},
    {"table": "CrossRepoRef", "kind": "extends", "source": "web:src/web_app/clock.py:SystemClock",
     "target": "shared:src/iryo_shared/contracts.py:Clock"},
]

# ── api ─────────────────────────────────────────────────────────────────────
REPOS += [{"name": "api", "dir": "api"}]
CASES += [
    case("XRP-011", A + "billing.py", "from iryo_shared.money import Price", "money", "import",
         peer(target("iryo_shared.money", "module", MONEY)), "api からピアへの import", entry=API),
    case("XRP-016", A + "billing.py", "from iryo_shared.log import Logger", "log", "import",
         peer(target("iryo_shared.log", "module", LOG)), "api からピアの log への import", entry=API),
    case("XRP-017", A + "billing.py", 'self.logger = Logger("請求")', "Logger", "call",
         peer(target("iryo_shared.log.Logger", "class", LOG),
              runtime=[target("iryo_shared.log.Logger.__init__", "method", LOG)]),
         "CrossRepoRef new。呼び出し元のクラスは InvoiceService", entry=API),
    case("XRP-012", A + "billing.py", 'self.logger.info("請求 " + amount.format())', "format", "call",
         peer(target("iryo_shared.money.Price.format", "method", MONEY)), "型付き引数 amount: Price から解決",
         entry=API),
    case("XRP-013", A + "billing.py", 'self.logger.info("請求 " + amount.format())', "info", "call",
         peer(target("iryo_shared.log.Logger.info", "method", LOG)), "コンストラクタで代入した属性", entry=API),
    case("XRP-018", A + "main.py", "from iryo_shared.money import Price", "money", "import",
         peer(target("iryo_shared.money", "module", MONEY)), "api の入口モジュールからの import", entry=API),
    case("XRP-014", A + "main.py", "print(service.charge(Price(5000)))", "Price", "call",
         peer(target("iryo_shared.money.Price", "class", MONEY),
              runtime=[target("iryo_shared.money.Price.__init__", "method", MONEY)]),
         "関数の中の new。呼び出し元のクラスは <module>", entry=API),
    case("XRP-015", A + "main.py", "print(service.charge(Price(5000)))", "charge", "call",
         resolved(target("api_service.billing.InvoiceService.charge", "method", A + "billing.py", "iryo-api")),
         "同じリポジトリ内の呼び出しは通常の MethodCalls", entry=API),
    case("NEG-001", A + "billing.py", "return LegacyPrice(yen).label()", "label", "call",
         resolved(target("iryo_shared_legacy.money.LegacyPrice.label", "method",
                         "api/forks/iryo-shared/src/iryo_shared_legacy/money.py")),
         "配布名 iryo-shared のフォークが api リポジトリ内にある。リポジトリ内の解決でありクロスリポジトリ辺ではない",
         entry=API),
    case("NEG-007", "api/tools/src/api_tools/report.py", 'return Logger("ツール").name', "Logger", "call",
         plain("unresolved"),
         "iryo-api-tools は iryo-shared を宣言しないのでピアは見えない (宣言のないピア依存)", entry=None),
]
DECL_PINS += [
    {"fq": "api_service.billing.InvoiceService.charge", "kind": "method", "file": A + "billing.py"},
]
CROSS_REPO_EDGES += [
    {"table": "CrossRepoRef", "kind": "import", "source": "api:service/src/api_service/billing.py:<module>",
     "target": "shared:src/iryo_shared/log.py:<module>"},
    {"table": "CrossRepoRef", "kind": "import", "source": "api:service/src/api_service/billing.py:<module>",
     "target": "shared:src/iryo_shared/money.py:<module>"},
    {"table": "CrossRepoRef", "kind": "new", "source": "api:service/src/api_service/billing.py:InvoiceService",
     "target": "shared:src/iryo_shared/log.py:Logger"},
    {"table": "CrossRepoCalls", "kind": None, "source": "api:service/src/api_service/billing.py:InvoiceService.charge",
     "target": "shared:src/iryo_shared/money.py:Price.format"},
    {"table": "CrossRepoCalls", "kind": None, "source": "api:service/src/api_service/billing.py:InvoiceService.charge",
     "target": "shared:src/iryo_shared/log.py:Logger.info"},
    {"table": "CrossRepoRef", "kind": "import", "source": "api:service/src/api_service/main.py:<module>",
     "target": "shared:src/iryo_shared/money.py:<module>"},
    {"table": "CrossRepoRef", "kind": "new", "source": "api:service/src/api_service/main.py:<module>",
     "target": "shared:src/iryo_shared/money.py:Price"},
]
