"""shop-api の設定。Cloud Run では Terraform が環境変数として注入する。"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    project: str = ""
    region: str = "asia-northeast1"
    worker_url: str = "http://127.0.0.1:8082"
    tasks_sa_email: str = ""
    tasks_queue: str = "payments"
    firestore_database: str = "(default)"
    faults_path: str = "ops/faults"
    # Cloud Tasks がワーカー応答を待つ上限。これを超えると Cloud Tasks が再配信する。
    task_dispatch_deadline_s: int = 15
    # ローカルモード（Cloud Tasks 無し）での疑似再配信回数
    local_max_attempts: int = 3
    # 設定されている場合、/internal/faults の操作にこのトークンを要求する
    demo_admin_token: str = ""
    # true の場合 Firestore を使わずプロセス内ストアで動作する
    in_memory: bool = False


def load_settings() -> Settings:
    """環境変数から設定を読む。``SHOP_IN_MEMORY=1`` ならローカルモード。"""
    env = os.environ
    return Settings(
        project=env.get("GOOGLE_CLOUD_PROJECT", ""),
        region=env.get("REGION", Settings.region),
        worker_url=env.get("WORKER_URL", Settings.worker_url).rstrip("/"),
        tasks_sa_email=env.get("TASKS_SA_EMAIL", ""),
        tasks_queue=env.get("TASKS_QUEUE", Settings.tasks_queue),
        firestore_database=env.get("FIRESTORE_DATABASE", Settings.firestore_database),
        faults_path=env.get("FAULTS_PATH", Settings.faults_path),
        task_dispatch_deadline_s=int(
            env.get("TASK_DISPATCH_DEADLINE_S", Settings.task_dispatch_deadline_s)
        ),
        local_max_attempts=int(env.get("LOCAL_MAX_ATTEMPTS", Settings.local_max_attempts)),
        demo_admin_token=env.get("DEMO_ADMIN_TOKEN", ""),
        in_memory=env.get("SHOP_IN_MEMORY", "").lower() in ("1", "true", "yes"),
    )
