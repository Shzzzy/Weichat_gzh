from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_compose_passes_configurable_internal_redis_url_to_api() -> None:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    api_environment = compose["services"]["api"]["environment"]

    assert api_environment["REDIS_URL"] == "${REDIS_URL_INTERNAL:-redis://redis:6379/0}"
    assert api_environment["REVIEWER_API_TOKEN"].startswith("${REVIEWER_API_TOKEN:-")
    assert api_environment["REVIEWER_IDENTITY"].startswith("${REVIEWER_IDENTITY:-")


def test_env_example_separates_host_and_container_redis_urls() -> None:
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")

    assert "REDIS_URL=redis://localhost:6379/0" in env_example
    assert "REDIS_URL_INTERNAL=redis://redis:6379/0" in env_example


def test_compose_has_dedicated_qa_worker_service() -> None:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    worker = compose["services"]["qa-worker"]
    assert worker["command"] == ["python", "-m", "wechat_ops.qa.worker"]
    assert worker["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert worker["environment"]["DATABASE_URL"].endswith(
        "@postgres:5432/${POSTGRES_DB:-wechat_ops}"
    )
    assert worker["stop_grace_period"] == "${QA_WORKER_STOP_GRACE_PERIOD:-12m}"
