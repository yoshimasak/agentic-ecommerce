#!/usr/bin/env bash
# Cymbal Store × SRE Agent デモの運用コントローラ。
#
#   scripts/demo-ctl.sh <サブコマンド> [オプション] [--] [引数...]
#
# ローカル一括起動（Cloud 不要、SHOP_IN_MEMORY=1）、Cloud 側の状態確認、課金停止 / 再開、
# シナリオ CLI の薄いラッパーをまとめる。詳細は `scripts/demo-ctl.sh -h`。
#
# 方針:
#   - リポジトリ内に一時ファイルを書かない（PID / ログは $DEMO_RUNTIME_DIR 配下）。
#   - 課金に効く操作（Spanner 削除、キュー pause/resume、terraform apply、deploy）は
#     実行前に確認プロンプトを出す（--yes で省略）。--dry-run は実行せずコマンドを表示する。
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

REGION=${REGION:-asia-northeast1}
PROJECT_ID=${PROJECT_ID:-}
VENV=${VENV:-$REPO_ROOT/.venv}
DEMO_RUNTIME_DIR=${DEMO_RUNTIME_DIR:-$HOME/.cache/agentic-ecommerce}
SPANNER_INSTANCE=${SPANNER_INSTANCE:-sre-knowledge}
TF_DIR=$REPO_ROOT/infra

# ローカル起動時のポート
LOCAL_WEB_PORT=${LOCAL_WEB_PORT:-8080}
LOCAL_API_PORT=${LOCAL_API_PORT:-8081}
LOCAL_WORKER_PORT=${LOCAL_WORKER_PORT:-8082}

# Cloud Tasks キュー（pause / resume の対象）
TASK_QUEUES=(payments sre-work swe-work sre-resolve)

DRY_RUN=0
ASSUME_YES=0
HARD=0

# ---------------------------------------------------------------------------
# 共通ユーティリティ
# ---------------------------------------------------------------------------

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[警告]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[エラー]\033[0m %s\n' "$*" >&2; exit 1; }

# 実行コマンドのラッパー。--dry-run なら表示のみ。
run() {
  if [[ $DRY_RUN == 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

# 標準出力を取り込みたい読み取り系コマンド用（dry-run では空文字を返す）。
capture() {
  if [[ $DRY_RUN == 1 ]]; then
    printf '[dry-run]' >&2
    printf ' %q' "$@" >&2
    printf '\n' >&2
    echo ""
  else
    "$@"
  fi
}

# y/N の確認。--yes または --dry-run なら即 true。
confirm() {
  local prompt=$1
  if [[ $ASSUME_YES == 1 || $DRY_RUN == 1 ]]; then
    return 0
  fi
  read -r -p "$prompt [y/N]: " answer
  [[ $answer == y || $answer == Y || $answer == yes ]]
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "$1 が見つかりません。インストールして PATH を通してください。"
}

resolve_project() {
  if [[ -z $PROJECT_ID ]]; then
    need_cmd gcloud
    PROJECT_ID=$(gcloud config get-value project 2>/dev/null || true)
  fi
  [[ -n $PROJECT_ID ]] || die "PROJECT_ID が未設定です（env PROJECT_ID か gcloud config set project）。"
}

gcloud_common() {
  printf -- '--project=%s' "$PROJECT_ID"
}

usage() {
  cat <<EOF
使い方: scripts/demo-ctl.sh <サブコマンド> [オプション] [--] [引数...]

ローカル（Cloud 不要、SHOP_IN_MEMORY=1）
  local               shop-api(:${LOCAL_API_PORT}) / shop-worker(:${LOCAL_WORKER_PORT}) / shop-web(:${LOCAL_WEB_PORT}) を
                      バックグラウンド起動し、URL を表示する
  local-stop          ローカル起動したプロセスを停止する
  local-status        各サービスの /healthz を確認する

Cloud（gcloud / terraform）
  status              Cloud Run・Spanner・Firestore・Cloud Tasks・Scheduler と課金要因の要約
  start               terraform apply → deploy.sh web/api/worker → smoke を順に実行する
  pause [--yes] [--hard]
                      課金を止める。Spanner が PROVISIONED ならインスタンスを削除（確認あり）、
                      FREE_INSTANCE なら維持。--hard で Cloud Tasks キューと Scheduler も pause
  resume [--yes]      Spanner が無ければ terraform で再作成 → 再インデックス案内 →
                      Cloud Tasks キュー / Scheduler を resume

シナリオ（scenarios/ の CLI ラッパー。Cloud Run の URL を自動解決）
  smoke  [--url URL|--proxy] [--] [smoke の引数...]
  faults [--url URL|--proxy] [--] show|set KEY=VALUE...|clear
  burst  [--url URL|--proxy] [--] --scenario 1|2|3 [burst の引数...]
      既定は gcloud run services proxy 経由（shop-api の ingress が INGRESS_TRAFFIC_ALL の場合のみ有効。
      infra 変数 shop_api_ingress 参照）。--url を渡すとその URL に --auth 付きで直接アクセスする。
      --local を渡すとローカル起動中の shop-api(http://127.0.0.1:${LOCAL_API_PORT}) を使う。

共通オプション
  --dry-run           実行せずコマンドを表示する（gcloud / terraform / docker を呼ばない）
  --yes, -y           確認プロンプトを省略する
  -h, --help          このヘルプ

環境変数
  PROJECT_ID          対象プロジェクト（既定: gcloud config get-value project）
  REGION              リージョン（既定: asia-northeast1）
  DEMO_RUNTIME_DIR    ローカル起動の PID / ログ置き場（既定: ~/.cache/agentic-ecommerce）
  VENV                Python 仮想環境（既定: <repo>/.venv）
  TF_STATE_BUCKET     terraform init 未実施のとき backend に使う GCS バケット
  DEMO_ADMIN_TOKEN    shop-api の /internal/faults 用トークン（scenarios CLI が X-Demo-Admin-Token に載せる）
EOF
}

# ---------------------------------------------------------------------------
# ローカル起動
# ---------------------------------------------------------------------------

activate_venv() {
  if [[ -f "$VENV/bin/activate" ]]; then
    # shellcheck disable=SC1091
    source "$VENV/bin/activate"
  else
    warn "仮想環境 $VENV が見つかりません。システムの python を使います（uv venv && uv sync を推奨）。"
  fi
  command -v uvicorn >/dev/null 2>&1 || die "uvicorn が見つかりません。仮想環境に shop/api, shop/worker, shop/web をインストールしてください。"
}

# モジュールが import できるか。shop/web が未インストールなら src をPYTHONPATH に足して再試行する。
module_available() {
  local module=$1 src_dir=$2
  if python -c "import $module" >/dev/null 2>&1; then
    return 0
  fi
  if [[ -d $src_dir ]] && PYTHONPATH="$src_dir${PYTHONPATH:+:$PYTHONPATH}" python -c "import $module" >/dev/null 2>&1; then
    export PYTHONPATH="$src_dir${PYTHONPATH:+:$PYTHONPATH}"
    warn "$module は未インストールのため $src_dir を PYTHONPATH に追加しました（uv pip install -e で解消できます）。"
    return 0
  fi
  return 1
}

wait_healthz() {
  local url=$1 name=$2 tries=${3:-40}
  local i
  for ((i = 0; i < tries; i++)); do
    if curl -fsS --max-time 2 "$url/healthz" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  warn "$name が $url/healthz に応答しません。ログ: $DEMO_RUNTIME_DIR/$name.log"
  return 1
}

# start_local_service <name> <port> <factory> [ENV=VALUE...]
start_local_service() {
  local name=$1 port=$2 factory=$3
  shift 3
  local pid_file="$DEMO_RUNTIME_DIR/$name.pid" log_file="$DEMO_RUNTIME_DIR/$name.log"

  if [[ -f $pid_file ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
    log "$name は既に起動しています (PID $(cat "$pid_file"))"
    return 0
  fi

  if [[ $DRY_RUN == 1 ]]; then
    printf '[dry-run] env SHOP_IN_MEMORY=1 %s uvicorn --factory %s --host 127.0.0.1 --port %s  >%s 2>&1 &\n' "$*" "$factory" "$port" "$log_file"
    return 0
  fi

  # 呼び出し元シェルが終了しても生き残るよう、新しいセッション（setsid）で起動して
  # SIGHUP を無視し、標準入力を切り離す。PID は起動した側が自分で書く。
  local -a env_kv=("SHOP_IN_MEMORY=1" "$@")
  setsid env "${env_kv[@]}" bash -c '
    trap "" HUP
    echo $$ >"$1"
    exec uvicorn --factory "$2" --host 127.0.0.1 --port "$3"
  ' _ "$pid_file" "$factory" "$port" </dev/null >"$log_file" 2>&1 &
  disown $! 2>/dev/null || true
  local i
  for ((i = 0; i < 20; i++)); do
    [[ -s $pid_file ]] && break
    sleep 0.1
  done
  log "$name を起動しました (PID $(cat "$pid_file" 2>/dev/null || echo '?'), http://127.0.0.1:$port, log: $log_file)"
}

cmd_local() {
  need_cmd curl
  mkdir -p "$DEMO_RUNTIME_DIR"
  activate_venv

  local api_url="http://127.0.0.1:$LOCAL_API_PORT"
  local worker_url="http://127.0.0.1:$LOCAL_WORKER_PORT"
  local web_url="http://127.0.0.1:$LOCAL_WEB_PORT"

  module_available shop_api "$REPO_ROOT/shop/api/src" || die "shop_api を import できません。"
  module_available shop_worker "$REPO_ROOT/shop/worker/src" || die "shop_worker を import できません。"

  start_local_service shop-api "$LOCAL_API_PORT" shop_api.main:build_app \
    "WORKER_URL=$worker_url" "DEMO_ADMIN_TOKEN=${DEMO_ADMIN_TOKEN:-}"
  start_local_service shop-worker "$LOCAL_WORKER_PORT" shop_worker.main:build_app \
    "API_URL=$api_url"

  local web_started=0
  if module_available shop_web "$REPO_ROOT/shop/web/src"; then
    start_local_service shop-web "$LOCAL_WEB_PORT" shop_web.main:build_app \
      "API_URL=$api_url" "DEMO_ADMIN_TOKEN=${DEMO_ADMIN_TOKEN:-}" "DEMO_DRAWER_ENABLED=true" \
      "INTAKE_URL=${INTAKE_URL:-}"
    web_started=1
  else
    warn "shop_web を import できないため shop-web の起動をスキップしました（shop/web が未作成または未インストール）。"
  fi

  if [[ $DRY_RUN == 1 ]]; then
    return 0
  fi

  wait_healthz "$api_url" shop-api || true
  wait_healthz "$worker_url" shop-worker || true
  [[ $web_started == 1 ]] && { wait_healthz "$web_url" shop-web || true; }

  cat <<EOF

ローカル起動が完了しました（SHOP_IN_MEMORY=1、Firestore / Cloud Tasks は使いません）。
  shop-api    $api_url      （例: curl $api_url/v1/products）
  shop-worker $worker_url
EOF
  [[ $web_started == 1 ]] && echo "  shop-web    $web_url      ← ブラウザで開く"
  cat <<EOF

  スモーク:   scripts/demo-ctl.sh smoke --local
  フォルト:   scripts/demo-ctl.sh faults --local -- show
  停止:       scripts/demo-ctl.sh local-stop
EOF
}

cmd_local_stop() {
  local name pid_file pid
  for name in shop-web shop-worker shop-api; do
    pid_file="$DEMO_RUNTIME_DIR/$name.pid"
    [[ -f $pid_file ]] || continue
    pid=$(cat "$pid_file")
    if kill -0 "$pid" 2>/dev/null; then
      if [[ $DRY_RUN == 1 ]]; then
        echo "[dry-run] kill $pid  # $name"
        continue
      fi
      kill "$pid" 2>/dev/null || true
      local i
      for ((i = 0; i < 20; i++)); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
      done
      kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
      log "$name を停止しました (PID $pid)"
    else
      log "$name は起動していません（古い PID ファイルを削除）"
    fi
    [[ $DRY_RUN == 1 ]] || rm -f "$pid_file"
  done
}

cmd_local_status() {
  need_cmd curl
  local name port pid_file status pid
  local failed=0
  printf '%-12s %-7s %-8s %s\n' SERVICE PORT PID HEALTHZ
  for entry in "shop-api:$LOCAL_API_PORT" "shop-worker:$LOCAL_WORKER_PORT" "shop-web:$LOCAL_WEB_PORT"; do
    name=${entry%%:*}
    port=${entry##*:}
    pid_file="$DEMO_RUNTIME_DIR/$name.pid"
    pid="-"
    if [[ -f $pid_file ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
      pid=$(cat "$pid_file")
    fi
    if status=$(curl -fsS --max-time 2 "http://127.0.0.1:$port/healthz" 2>/dev/null); then
      printf '%-12s %-7s %-8s OK %s\n' "$name" "$port" "$pid" "$status"
    else
      printf '%-12s %-7s %-8s NG\n' "$name" "$port" "$pid"
      failed=1
    fi
  done
  return $failed
}

# ---------------------------------------------------------------------------
# Cloud: status / pause / resume / start
# ---------------------------------------------------------------------------

spanner_instance_type() {
  # 出力: FREE_INSTANCE | PROVISIONED | NOT_FOUND | UNKNOWN
  # --dry-run では describe コマンドを表示し、課金停止の経路が見えるよう PROVISIONED と仮定する。
  if [[ $DRY_RUN == 1 ]]; then
    run gcloud spanner instances describe "$SPANNER_INSTANCE" "$(gcloud_common)" --format='value(instanceType)' >&2
    echo "  （dry-run のため PROVISIONED と仮定して続行）" >&2
    echo "PROVISIONED"
    return 0
  fi
  local out
  if out=$(gcloud spanner instances describe "$SPANNER_INSTANCE" "$(gcloud_common)" --format='value(instanceType)' 2>/dev/null); then
    [[ -n $out ]] && echo "$out" || echo "UNKNOWN"
  else
    echo "NOT_FOUND"
  fi
}

cmd_status() {
  need_cmd gcloud
  resolve_project
  log "プロジェクト: $PROJECT_ID / リージョン: $REGION"

  log "Cloud Run サービス（min/max インスタンス）"
  run gcloud run services list "$(gcloud_common)" --region="$REGION" \
    --format="table(metadata.name:label=SERVICE, spec.template.metadata.annotations['autoscaling.knative.dev/minScale']:label=MIN, spec.template.metadata.annotations['autoscaling.knative.dev/maxScale']:label=MAX, metadata.labels['commit-sha']:label=COMMIT, status.url:label=URL)" || true

  log "Spanner インスタンス"
  run gcloud spanner instances list "$(gcloud_common)" \
    --format="table(name.basename():label=INSTANCE, instanceType:label=TYPE, edition:label=EDITION, processingUnits:label=PU, state:label=STATE)" || true

  log "Firestore データベース"
  run gcloud firestore databases list "$(gcloud_common)" \
    --format="table(name.basename():label=DATABASE, type:label=TYPE, locationId:label=LOCATION, databaseEdition:label=EDITION)" || true

  log "Cloud Tasks キュー"
  run gcloud tasks queues list "$(gcloud_common)" --location="$REGION" \
    --format="table(name.basename():label=QUEUE, state:label=STATE, rateLimits.maxDispatchesPerSecond:label=QPS, retryConfig.maxAttempts:label=ATTEMPTS)" || true

  log "Cloud Scheduler ジョブ"
  run gcloud scheduler jobs list "$(gcloud_common)" --location="$REGION" \
    --format="table(name.basename():label=JOB, state:label=STATE, schedule:label=SCHEDULE)" || true

  log "課金要因の要約"
  local itype
  itype=$(spanner_instance_type)
  case "$itype" in
    FREE_INSTANCE) echo "  Spanner  : FREE_INSTANCE（90 日無料トライアル）→ \$0。pause では削除しない" ;;
    PROVISIONED) echo "  Spanner  : PROVISIONED → 時間課金中（100 PU で月額約 \$85、README 参照）。pause で削除できる" ;;
    NOT_FOUND) echo "  Spanner  : インスタンス $SPANNER_INSTANCE なし → \$0（resume で再作成）" ;;
    *) echo "  Spanner  : 種別不明（$itype）" ;;
  esac
  echo "  Cloud Run: 全サービス min-instances=0 → 待機中は \$0（リクエスト処理中のみ課金）"
  echo "  Firestore / Cloud Tasks / Pub/Sub / Secret Manager: 無料枠内で収まる想定（README「想定コスト」）"
  echo "  Scheduler: ジョブが ENABLED なら毎分 sre-intake を起こす（datadog_enabled=true のときのみ作成）"
}

pause_queues() {
  local q
  for q in "${TASK_QUEUES[@]}"; do
    run gcloud tasks queues pause "$q" "$(gcloud_common)" --location="$REGION" --quiet || warn "キュー $q を pause できませんでした（未作成の可能性）"
  done
}

resume_queues() {
  local q
  for q in "${TASK_QUEUES[@]}"; do
    run gcloud tasks queues resume "$q" "$(gcloud_common)" --location="$REGION" --quiet || warn "キュー $q を resume できませんでした（未作成の可能性）"
  done
}

# scheduler_jobs <pause|resume>
scheduler_jobs() {
  local action=$1 jobs job
  jobs=$(capture gcloud scheduler jobs list "$(gcloud_common)" --location="$REGION" --format='value(name.basename())' 2>/dev/null || true)
  if [[ -z $jobs ]]; then
    echo "  Cloud Scheduler ジョブはありません"
    return 0
  fi
  for job in $jobs; do
    run gcloud scheduler jobs "$action" "$job" "$(gcloud_common)" --location="$REGION" --quiet || warn "ジョブ $job を $action できませんでした"
  done
}

cmd_pause() {
  need_cmd gcloud
  resolve_project
  log "課金停止（プロジェクト: $PROJECT_ID）"

  local itype
  itype=$(spanner_instance_type)
  case "$itype" in
    PROVISIONED)
      echo "Spanner インスタンス $SPANNER_INSTANCE は PROVISIONED（有料）です。"
      echo "削除すると CodeDoc グラフも消えますが、resume → knowledge/run-reindex.sh で再生成できます。"
      if confirm "Spanner インスタンス $SPANNER_INSTANCE を削除しますか？"; then
        run gcloud spanner instances delete "$SPANNER_INSTANCE" "$(gcloud_common)" --quiet
        log "Spanner インスタンスを削除しました（Terraform state とは乖離します。resume で再作成してください）"
      else
        log "Spanner の削除をスキップしました"
      fi
      ;;
    FREE_INSTANCE)
      log "Spanner インスタンス $SPANNER_INSTANCE は FREE_INSTANCE（無料）のため維持します"
      ;;
    NOT_FOUND)
      log "Spanner インスタンス $SPANNER_INSTANCE は存在しません（既に削除済み）"
      ;;
    *)
      warn "Spanner インスタンスの種別を判定できませんでした（$itype）。手動で確認してください"
      ;;
  esac

  log "Cloud Run: 全サービス min-instances=0 のため、リクエストが無ければ課金は発生しません（操作不要）"

  if [[ $HARD == 1 ]]; then
    log "--hard: Cloud Tasks キューを pause します（アラート処理 / 決済配信が止まります）"
    pause_queues
    log "--hard: Cloud Scheduler ジョブを pause します"
    scheduler_jobs pause
  else
    echo "  （--hard を付けると Cloud Tasks キューと Cloud Scheduler も pause し、SRE Agent の自動調査を止めます）"
  fi
}

terraform_ready() {
  need_cmd terraform
  if [[ -d "$TF_DIR/.terraform" ]]; then
    return 0
  fi
  [[ -n ${TF_STATE_BUCKET:-} ]] || die "infra/ が terraform init されていません。TF_STATE_BUCKET=<state バケット> を指定するか、先に terraform -chdir=infra init を実行してください。"
  run terraform -chdir="$TF_DIR" init -input=false -backend-config="bucket=$TF_STATE_BUCKET"
}

tf_var_args() {
  # PROJECT_ID / REGION を terraform 変数として渡す（tfvars があればそちらが優先される）
  printf -- '-var=project_id=%s -var=region=%s' "$PROJECT_ID" "$REGION"
}

cmd_resume() {
  need_cmd gcloud
  resolve_project
  log "再開（プロジェクト: $PROJECT_ID）"

  local itype
  itype=$(spanner_instance_type)
  if [[ $itype == NOT_FOUND ]]; then
    log "Spanner インスタンスが無いため Terraform で再作成します（変数 spanner_instance_type に従う）"
    terraform_ready
    if confirm "terraform apply（Spanner インスタンス / データベース / IAM のみ）を実行しますか？"; then
      # shellcheck disable=SC2046
      run terraform -chdir="$TF_DIR" apply -input=false $(tf_var_args) \
        -target=google_spanner_instance.knowledge \
        -target=google_spanner_database.graph \
        -target=google_spanner_database_iam_member.sre_graph \
        -target=google_spanner_database_iam_member.indexer_user \
        -target=google_project_iam_member.spanner_agent_aiplatform
    fi
    cat <<EOF

CodeDoc グラフは空です。次のコマンドで再インデックスしてください（docker が必要、数十分かかります）:
  knowledge/run-reindex.sh setup
  knowledge/run-reindex.sh index "\$(git rev-parse HEAD)"
EOF
    if [[ -x "$REPO_ROOT/knowledge/run-reindex.sh" ]] && confirm "今すぐ再インデックスを実行しますか？"; then
      run "$REPO_ROOT/knowledge/run-reindex.sh" setup
      run "$REPO_ROOT/knowledge/run-reindex.sh" index "$(git -C "$REPO_ROOT" rev-parse HEAD)"
    fi
  else
    log "Spanner インスタンス $SPANNER_INSTANCE は存在します（$itype）"
  fi

  log "Cloud Tasks キューを resume します"
  resume_queues
  log "Cloud Scheduler ジョブを resume します"
  scheduler_jobs resume
  log "完了。scripts/demo-ctl.sh status で確認してください"
}

cmd_start() {
  need_cmd gcloud
  resolve_project
  terraform_ready
  log "1/3 terraform apply（プロジェクト: $PROJECT_ID）"
  if confirm "terraform apply を実行しますか？"; then
    # shellcheck disable=SC2046
    run terraform -chdir="$TF_DIR" apply -input=false $(tf_var_args)
  fi

  log "2/3 Cymbal Store の 3 サービスをビルド・デプロイ（scripts/deploy.sh）"
  if confirm "web / api / worker をデプロイしますか？（docker build + push + gcloud run deploy）"; then
    local svc
    for svc in web api worker; do
      if [[ $DRY_RUN == 1 ]]; then
        DRY_RUN=1 PROJECT_ID=$PROJECT_ID REGION=$REGION run "$SCRIPT_DIR/deploy.sh" "$svc"
      else
        PROJECT_ID=$PROJECT_ID REGION=$REGION "$SCRIPT_DIR/deploy.sh" "$svc"
      fi
    done
  fi

  log "3/3 スモークテスト"
  cmd_scenario smoke
}

# ---------------------------------------------------------------------------
# シナリオ CLI ラッパー
# ---------------------------------------------------------------------------

service_url() {
  capture gcloud run services describe "$1" "$(gcloud_common)" --region="$REGION" --format='value(status.url)'
}

PROXY_PID=""
stop_proxy() {
  if [[ -n $PROXY_PID ]] && kill -0 "$PROXY_PID" 2>/dev/null; then
    kill "$PROXY_PID" 2>/dev/null || true
    wait "$PROXY_PID" 2>/dev/null || true
  fi
}

# cmd_scenario <smoke|faults|burst> [--url URL|--proxy|--local] [--port N] [--] [引数...]
cmd_scenario() {
  local scenario=$1
  shift
  local mode=proxy url="" port=$LOCAL_API_PORT
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --url)
        [[ $# -ge 2 ]] || die "--url には URL が必要です"
        mode=url
        url=$2
        shift 2
        ;;
      --proxy) mode=proxy; shift ;;
      --local) mode=local; shift ;;
      --port)
        [[ $# -ge 2 ]] || die "--port には番号が必要です"
        port=$2
        shift 2
        ;;
      --) shift; break ;;
      *) break ;;
    esac
  done

  activate_venv
  python -c "import shop_scenarios" >/dev/null 2>&1 || die "shop_scenarios を import できません（uv pip install -e scenarios）。"

  local -a args=()
  case "$mode" in
    local)
      args=(--api-url "http://127.0.0.1:$port")
      ;;
    url)
      args=(--api-url "$url" --auth)
      ;;
    proxy)
      need_cmd gcloud
      resolve_project
      log "gcloud run services proxy shop-api → http://127.0.0.1:$port（shop-api の ingress が INTERNAL_ONLY の場合は到達できません。infra 変数 shop_api_ingress を参照）"
      if [[ $DRY_RUN == 1 ]]; then
        run gcloud run services proxy shop-api "$(gcloud_common)" --region="$REGION" --port="$port"
      else
        gcloud run services proxy shop-api "$(gcloud_common)" --region="$REGION" --port="$port" >"$DEMO_RUNTIME_DIR/proxy-shop-api.log" 2>&1 &
        PROXY_PID=$!
        trap stop_proxy EXIT
        wait_healthz "http://127.0.0.1:$port" proxy-shop-api 60 || die "プロキシ経由で shop-api に到達できません。ログ: $DEMO_RUNTIME_DIR/proxy-shop-api.log"
      fi
      args=(--api-url "http://127.0.0.1:$port")
      ;;
  esac

  if [[ $scenario == burst ]]; then
    echo "  ヒント: sre-intake へのアラート Push が必要なら --intake-url <URL> を引数に渡してください（省略時はスキップ）。"
  fi

  mkdir -p "$DEMO_RUNTIME_DIR"
  run python -m "shop_scenarios.$scenario" "${args[@]}" "$@"
}

# ---------------------------------------------------------------------------
# エントリポイント
# ---------------------------------------------------------------------------

main() {
  [[ $# -ge 1 ]] || { usage; exit 2; }
  local cmd=$1
  shift

  # 共通オプションを取り出す（サブコマンド固有の引数は残す）
  local -a rest=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --dry-run) DRY_RUN=1; shift ;;
      --yes | -y) ASSUME_YES=1; shift ;;
      --hard) HARD=1; shift ;;
      -h | --help) usage; exit 0 ;;
      --) rest+=("$@"); break ;;
      *) rest+=("$1"); shift ;;
    esac
  done
  set -- "${rest[@]+"${rest[@]}"}"

  case "$cmd" in
    -h | --help | help) usage ;;
    local) cmd_local "$@" ;;
    local-stop) cmd_local_stop "$@" ;;
    local-status) cmd_local_status "$@" ;;
    status) cmd_status "$@" ;;
    pause) cmd_pause "$@" ;;
    resume) cmd_resume "$@" ;;
    start) cmd_start "$@" ;;
    smoke | faults | burst) cmd_scenario "$cmd" "$@" ;;
    *)
      echo "不明なサブコマンド: $cmd" >&2
      usage >&2
      exit 2
      ;;
  esac
}

main "$@"
