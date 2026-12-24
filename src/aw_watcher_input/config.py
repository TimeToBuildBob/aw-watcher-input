import re

from aw_core.config import load_config_toml

default_config = """
[aw-watcher-input]
poll_time = 5

[aw-watcher-input-testing]
poll_time = 5
""".strip()

_DURATION_RE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", re.IGNORECASE)
_UNIT_SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600}


def load_config(testing: bool):
    section = "aw-watcher-input" + ("-testing" if testing else "")
    return load_config_toml("aw-watcher-input", default_config)[section]


def parse_duration(value) -> float:
    """Parse a poll time like 5, "5", "30s", "2 m" or "1H" into seconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = _DURATION_RE.fullmatch(str(value))
    if not match:
        raise ValueError(f"invalid duration {value!r}, use e.g. 5, 30s, 2m or 1h")
    number, unit = match.groups()
    return float(number) * _UNIT_SECONDS[unit.lower()]
