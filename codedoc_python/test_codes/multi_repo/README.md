# multi_repo: リポジトリをまたぐ解決のフィクスチャ F3

三つのリポジトリを並べて取り込み、互いをピアにして `crossref` の辺を検証するフィクスチャ。ケースは 25 件、クロスリポジトリ辺は 17 本 (2026-10-07)。
`evaluate` は誤答 0、完全性、辺の集合の完全一致を判定する。

| リポジトリ | ユニット (配布名) | 役割 |
|---|---|---|
| `shared` | `iryo-shared` | 共有ライブラリ。`iryo_shared` (金額、ログ、時計の抽象) と、負の対照用の `textkit`、`calendar`、`yaml` |
| `web` | `iryo-web` | `iryo-shared`、PyYAML、six を宣言する Web 受付。自前の `textkit` と同名クラス `Logger` を持つ |
| `api` | `iryo-api` (`service/`)、`iryo-shared` (`forks/iryo-shared/`)、`iryo-api-tools` (`tools/`) | 請求 API。同じ配布名のフォークと、ピアを宣言しないツール |

## 辺 (完全一致)

`ground_truth/cases.py` の `CROSS_REPO_EDGES` が正解。端点は `<リポジトリ>:<リポジトリ内パス>:<qualname>`。
呼び出しは呼び出し元のメンバーから、`new` と `extends` は所有クラスから、`import` は `<module>` から出る (仕様 §7.3)。

| 種類 | 出どころ | 行き先 |
|---|---|---|
| CrossRepoRef import | `web` の `orders.py` と `clock.py`、`api` の `billing.py` と `main.py` | `iryo_shared.money`、`log`、`contracts` の `<module>` |
| CrossRepoRef new | `OrderService`、`InvoiceService`、`api` の `main.py` の `<module>` | `Price`、`Logger` |
| CrossRepoRef extends | `SystemClock` | `Clock` |
| CrossRepoCalls | `OrderService.total`、`InvoiceService.charge` | `Price.add`、`Price.amount`、`Price.format`、`money_round`、`Logger.info` |

`check_ground_truth.py` は、ピアを行き先とするケースから辺を導き、`CROSS_REPO_EDGES` と完全に同じかを調べる。

## 負の対照 (辺を作らない)

| ケース | 仕様 §8.1 の項目 | 期待値 |
|---|---|---|
| NEG-005 | 同じモジュールパスが二つのリポジトリにある (`textkit.format`) | 重複なので曖昧 (G5) |
| NEG-001 | 配布名 `iryo-shared` のフォークが `api` にもある | フォーク (`iryo_shared_legacy`) へのリポジトリ内の解決 |
| NEG-002 | ピアのパッケージが標準ライブラリと同名 (`calendar`) | ピア側は隠れ、標準ライブラリ (external stdlib) |
| NEG-003 | ピアのパッケージがインストール済みの第三者パッケージと同名 (`yaml` と PyYAML) | 隠れて曖昧 (G5) |
| NEG-007 | ピア依存を宣言していない (`iryo-api-tools`) | 見えないので unresolved。実行しない |
| NEG-004 | どのリポジトリも所有しない第三者パッケージ (six) | external six。crossref は所有者なしとして落とす |
| NEG-006 | 単純名が同じ別クラス (`web` の `Logger.info`) | リポジトリ内の解決。名前で結合しない |

## 実行時モデル

ユニットは自分の import ルート、リポジトリ内の依存のルート、ピアのルート、環境の site-packages の順に見る (仕様 §3.3)。ピアは標準ライブラリより後ろにある。
オラクルの入口では `pythonpath` を `sys.path` の先頭に、`sitepath` (ピアのルート) を site-packages の直前に置く。そのため `calendar` は標準ライブラリ、`yaml` はピアのものになる。

## 道具

`codedoc_python/` で実行する。

```bash
uv run --python 3.12 python test_codes/_gt/generate_manifest.py test_codes/multi_repo
uv run --python 3.12 python test_codes/_gt/check_ground_truth.py test_codes/multi_repo
uv run --python 3.12 python test_codes/_gt/trace_oracle.py test_codes/multi_repo
```

製品コードにコメントは書かない。同名の衝突と重複は検証の本体なので残す。
