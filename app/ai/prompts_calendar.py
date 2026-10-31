from pathlib import Path

CALENDAR_SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "calendar.md").read_text(encoding="utf-8").strip()

