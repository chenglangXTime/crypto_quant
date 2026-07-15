import plistlib
import re
from pathlib import Path


def _load(name: str) -> dict[str, object]:
    path = Path("scripts") / name
    return plistlib.loads(path.read_bytes())


def test_daily_launchd_template_runs_at_eight_without_credentials() -> None:
    path = Path("scripts/com.crypto-advisor.daily.plist.example")
    raw = path.read_text(encoding="utf-8")
    config = _load(path.name)

    assert config["StartCalendarInterval"] == {"Hour": 8, "Minute": 0}
    assert any(str(item).endswith("/main_agent.py") for item in config["ProgramArguments"])
    assert config["ProgramArguments"][-2:] == ["scheduled", "daily"]
    assert "daily_brief_push.py" not in raw
    assert "cron" not in raw.lower()
    assert "EnvironmentVariables" not in raw
    assert "SERVERCHAN_SENDKEY" not in raw
    assert re.search(r"SCT[0-9A-Za-z_-]{8,}", raw) is None


def test_event_launchd_template_uses_four_hour_slots_except_daily_hour() -> None:
    path = Path("scripts/com.crypto-advisor.events.plist.example")
    raw = path.read_text(encoding="utf-8")
    config = _load(path.name)

    assert config["StartCalendarInterval"] == [
        {"Hour": 0, "Minute": 0},
        {"Hour": 4, "Minute": 0},
        {"Hour": 12, "Minute": 0},
        {"Hour": 16, "Minute": 0},
        {"Hour": 20, "Minute": 0},
    ]
    assert any(str(item).endswith("/main_agent.py") for item in config["ProgramArguments"])
    assert config["ProgramArguments"][-2:] == ["scheduled", "event"]
    assert "daily_brief_push.py" not in raw
    assert "cron" not in raw.lower()
    assert "EnvironmentVariables" not in raw
    assert "SERVERCHAN_SENDKEY" not in raw
    assert re.search(r"SCT[0-9A-Za-z_-]{8,}", raw) is None
