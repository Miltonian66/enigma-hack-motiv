"""M1: панель отладки и переключатель абонентов зависят только от debug=true в ответе /api/session."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "ui" / "ui_check.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="нужен node")


def run(mode):
    r = subprocess.run(["node", str(SCRIPT), mode], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_subscriber_never_sees_debug_even_with_user_debug_events():
    assert run("plain") == {"dbgHidden": True, "leftHidden": True, "subs": 0}


def test_team_sees_panel_and_all_subscribers():
    assert run("debug") == {"dbgHidden": False, "leftHidden": False, "subs": 11}


def test_session_error_shows_message_not_silent():
    """M7: /api/session вернул 401 -> понятное сообщение сервера, чат не молчит."""
    assert run("err401") == {"warn": ["Сессия истекла. Откройте чат заново из приложения."]}


def test_session_500_without_json_shows_message():
    w = run("err500")["warn"]
    assert len(w) == 1 and "500" in w[0]
