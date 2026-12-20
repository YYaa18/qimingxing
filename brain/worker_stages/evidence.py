"""Shared presentation-independent evidence conventions for Worker stages."""

VIEWPORTS = tuple((width, height, theme)
                  for width, height in ((375, 812), (1280, 800))
                  for theme in ("light", "dark"))
VIEWS = tuple(f"{width}-{theme}" for width, _, theme in VIEWPORTS)
PRIMARY_VIEW = VIEWS[0]


def json_body(text):
    """Accept a single optional Markdown fence. Never extract JSON from prose."""
    text = text.strip()
    lines = text.splitlines()
    if (len(lines) >= 3 and lines[0].strip().lower() in ("```", "```json", "``` json")
            and lines[-1].strip() == "```"):
        return "\n".join(lines[1:-1])
    return text


def case_checks(cases):
    return [{"kind": "exploration", "case_id": f"case-{i}", "ref": case.get("experience")} for i, case in enumerate(cases, 1)]
