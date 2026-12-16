"""Load readable, packaged prompt templates and render explicit placeholders."""

import re
from functools import lru_cache
from importlib.resources import files

from desktop_agent.i18n import PRODUCT_NAME

_PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")
_SECTION = re.compile(r"(?m)^## ([a-z][a-z0-9_]*)\s*$")


@lru_cache(maxsize=32)
def _read_prompt(filename: str) -> str:
    """Read a packaged prompt once per process."""
    return (
        files("desktop_agent.infrastructure")
        .joinpath("prompts", filename)
        .read_text(encoding="utf-8")
        .strip()
    )


def render_prompt(filename: str, /, **values: object) -> str:
    """Render ``{{UPPER_CASE}}`` placeholders without interpreting prompt braces."""
    template = _read_prompt(filename)
    values.setdefault("PRODUCT_NAME", PRODUCT_NAME)
    missing = set(_PLACEHOLDER.findall(template)) - values.keys()
    if missing:
        raise ValueError(f"Missing prompt values: {', '.join(sorted(missing))}")
    rendered = _PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), template)
    return rendered


def render_prompt_section(filename: str, section: str, /, **values: object) -> str:
    """Render one named Markdown section from a prompt-fragments file."""
    content = _read_prompt(filename)
    sections = _SECTION.split(content)
    fragments = dict(zip(sections[1::2], sections[2::2], strict=True))
    try:
        fragment = fragments[section].strip()
    except KeyError as exc:
        raise ValueError(f"Unknown prompt section {section!r} in {filename!r}") from exc
    values.setdefault("PRODUCT_NAME", PRODUCT_NAME)
    missing = set(_PLACEHOLDER.findall(fragment)) - values.keys()
    if missing:
        raise ValueError(f"Missing prompt values: {', '.join(sorted(missing))}")
    rendered = _PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), fragment)
    return rendered
