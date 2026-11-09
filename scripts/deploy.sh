#!/usr/bin/env bash
# Cloud Run サービス 1 つをビルド・push・デプロイし、ビルド元コミットのラベルを付ける。
#
#   scripts/deploy.sh <web|api|worker|sre-intake|sre-agent|swe-agent|sre-orchestrator|sre-webhooks> [sha]
#
# - sha の既定は HEAD。イメージは作業ツリーからビルドするため、sha はチェックアウト中の
#   コミットでなければならず、作業ツリーが汚れていると ALLOW_DIRTY=1 が無い限り拒否する。
# - Terraform（infra/run.tf, infra/sre_run.tf）がサービス設定（env 含む）を所有し、本スクリプトは
#   イメージと commit-sha ラベルだけを差し替える。SHOP_SHA はビルド引数でイメージに焼き込むため、
#   後から terraform apply しても消えない。
# - ビルドコンテキストはリポジトリルート（shop/common / scenarios / sre/common を同梱するため）。
# - sre-webhooks は sre-intake のイメージを使う（args で別エントリポイントを起動）。
#   `deploy.sh sre-intake` は sre-webhooks も同時に更新する。
# - sre-agent は BETA ステージのサンドボックス設定を保つため gcloud beta を使う。
#
# 環境変数:
#   PROJECT_ID   対象プロジェクト（既定: gcloud config get-value project）
#   REGION       リージョン（既定: asia-northeast1）
#   ALLOW_DIRTY  1 で作業ツリーの汚れを許容
#   DRY_RUN      1 で実行せずコマンドを表示するだけ
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
使い方: scripts/deploy.sh <web|api|worker|sre-intake|sre-agent|swe-agent|sre-orchestrator|sre-webhooks> [sha]

  web / api / worker            Cymbal Store（shop/<svc>/Dockerfile → Artifact Registry "shop"）
  sre-intake / sre-agent /
  swe-agent / sre-orchestrator / sre-webhooks
                                SRE & SWE Agent（sre/・swe/ → Artifact Registry "sre"）

環境変数: PROJECT_ID, REGION(既定 asia-northeast1), ALLOW_DIRTY=1, DRY_RUN=1
EOF
  exit 2
}

[[ $# -eq 1 || $# -eq 2 ]] || usage
target=$1

REGION=${REGION:-asia-northeast1}
PROJECT_ID=${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}
if [[ -z "$PROJECT_ID" ]]; then
  echo "deploy.sh: PROJECT_ID が未設定です（env PROJECT_ID か gcloud config set project）" >&2
  exit 1
fi

# 実行コマンドのラッパー（DRY_RUN=1 なら表示のみ）
run() {
  if [[ "${DRY_RUN:-}" == 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

# target → Dockerfile / リポジトリ / イメージ名 / デプロイ先サービス群 / gcloud コンポーネント
case "$target" in
  web | api | worker)
    dockerfile="shop/$target/Dockerfile"
    repo=shop
    image_name="shop-$target"
    services=("shop-$target")
    gcloud_run=(gcloud run)
    ;;
  sre-intake)
    dockerfile="sre/intake/Dockerfile"
    repo=sre
    image_name="sre-intake"
    services=(sre-intake sre-webhooks)
    gcloud_run=(gcloud run)
    ;;
  sre-webhooks)
    dockerfile="sre/intake/Dockerfile"
    repo=sre
    image_name="sre-intake"
    services=(sre-webhooks)
    gcloud_run=(gcloud run)
    ;;
  sre-agent)
    dockerfile="sre/agent/Dockerfile"
    repo=sre
    image_name="sre-agent"
    services=(sre-agent)
    gcloud_run=(gcloud beta run)
    ;;
  swe-agent)
    dockerfile="swe/agent/Dockerfile"
    repo=sre
    image_name="swe-agent"
    services=(swe-agent)
    gcloud_run=(gcloud beta run)
    ;;
  sre-orchestrator)
    dockerfile="sre/orchestrator/Dockerfile"
    repo=sre
    image_name="sre-orchestrator"
    services=(sre-orchestrator)
    gcloud_run=(gcloud run)
    ;;
  *) usage ;;
esac

# ビルドコンテキストはリポジトリルート
cd "$(git rev-parse --show-toplevel)"

if [[ "${ALLOW_DIRTY:-}" != 1 && -n "$(git status --porcelain)" ]]; then
  echo "deploy.sh: 作業ツリーに未コミットの変更があります。コミットするか ALLOW_DIRTY=1 を指定してください" >&2
  git status --short >&2
  exit 1
fi

ref=${2:-HEAD}
head=$(git rev-parse HEAD)
sha=$(git rev-parse --verify --quiet "${ref}^{commit}") || {
  echo "deploy.sh: '$ref' はコミットではありません" >&2
  exit 1
}
if [[ "$sha" != "$head" ]]; then
  echo "deploy.sh: $sha はチェックアウト中のコミット $head ではないため、イメージとラベルが一致しません" >&2
  exit 1
fi

image="${REGION}-docker.pkg.dev/${PROJECT_ID}/${repo}/${image_name}:${sha}"

build_args=(--build-arg "SHOP_SHA=${sha}")
if [[ "$target" == sre-agent || "$target" == swe-agent ]]; then
  # codedoc イメージが gql / impact スキルを提供する
  codedoc_image=$(cat knowledge/codedoc-image.txt)
  build_args+=(--build-arg "CODEDOC_IMAGE=${codedoc_image}")
fi

echo "== build  $image"
run docker build --platform linux/amd64 "${build_args[@]}" -f "$dockerfile" -t "$image" .
echo "== push   $image"
run docker push "$image"

for service in "${services[@]}"; do
  echo "== deploy $service"
  run "${gcloud_run[@]}" deploy "$service" \
    --image "$image" \
    --region "$REGION" \
    --project "$PROJECT_ID" \
    --update-labels "commit-sha=${sha:0:12}" \
    --quiet
done
