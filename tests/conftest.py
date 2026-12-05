import os
os.environ["MOCK_LATENCY"] = "0"
os.environ["STAND_LOGIN"] = "tester"
os.environ["STAND_PASSWORD"] = "secret-test"
os.environ.setdefault("STAND_SUB_PASSWORD", "mock-sub")
os.environ.setdefault("TEAM_LOGIN", "team")
os.environ.setdefault("TEAM_PASSWORD", "team")
os.environ["CONFIRM_MIN_DELAY"] = "0"
os.environ["DEBUG_PANEL"] = "1"
os.environ["TEAM_KEY"] = "test-team-key"
for _k in ("LLM_BASE_URL", "LLM_API_KEY"):
    os.environ.pop(_k, None)


import pytest


@pytest.fixture(autouse=True)
def _clean_stand_auth_cache():
    """Кэш токенов и отказов стенда живёт на процесс: между тестами сбрасываем (мок пересоздаёт токены)."""
    from app.stand import client
    client.clear_auth_cache()
    yield
    client.clear_auth_cache()
