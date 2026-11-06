import pytest

from sre_orchestrator.config import Settings, load_settings

REQUIRED = {
    "GOOGLE_CLOUD_PROJECT": "demo-project",
    "GITHUB_REPO": "yoshimasak/agentic-ecommerce",
    "GITHUB_WRITE_TOKEN": "ghp_write_canary",
    "KNOWLEDGE_DATABASE": (
        "projects/demo-project/instances/sre-knowledge/databases/shop-graph"
    ),
}


def test_settings_defaults_required_values_and_secret_handling():
    assert load_settings(REQUIRED) == Settings(
        google_cloud_project="demo-project",
        github_repo="yoshimasak/agentic-ecommerce",
        github_write_token="ghp_write_canary",
        knowledge_database=REQUIRED["KNOWLEDGE_DATABASE"],
        pr_base_branch="main",
        git_author_name="sre-agent",
        # The token owner's ID-based noreply address, never sre-agent@users.noreply...
        git_author_email="yoshimasak@users.noreply.github.com",
    )
    # A secret version added by pasting into --data-file=- ends with a newline.
    settings = load_settings({**REQUIRED, "GITHUB_WRITE_TOKEN": " ghp_write_canary\n"})
    assert settings.github_write_token == "ghp_write_canary"
    assert "ghp_write_canary" not in repr(settings)
    assert load_settings({**REQUIRED, "PR_BASE_BRANCH": "develop"}).pr_base_branch == (
        "develop"
    )

    for name in REQUIRED:
        for missing in (
            {k: v for k, v in REQUIRED.items() if k != name},
            {**REQUIRED, name: ""},
        ):
            with pytest.raises(ValueError, match=name):
                load_settings(missing)
    with pytest.raises(ValueError, match="GITHUB_WRITE_TOKEN"):
        load_settings({**REQUIRED, "GITHUB_WRITE_TOKEN": "\n"})
