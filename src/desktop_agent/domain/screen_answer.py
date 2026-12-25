"""Validated presentation options for the on-screen answer card."""

import re
from dataclasses import dataclass

SHAPES = ("squircle", "rectangle", "rounded rectangle", "ellipse", "pill")
POSITIONS = (
    "pointer", "center", "top left", "top center", "top right",
    "bottom left", "bottom center", "bottom right",
)
ANIMATIONS = ("words", "typewriter", "fade", "instant")
DEFAULT_SCREEN_ANSWER_DURATION = 3.5
MIN_SCREEN_ANSWER_DURATION = 0.5
MAX_SCREEN_ANSWER_DURATION = 300.0


@dataclass(frozen=True, slots=True)
class ScreenAnswerStyle:
    shape: str = "squircle"
    background: str | None = None
    foreground: str | None = None
    position: str = "pointer"
    animation: str = "words"
    anchor: tuple[float, float] | None = None
    duration_seconds: float = DEFAULT_SCREEN_ANSWER_DURATION

    @classmethod
    def from_options(cls, options: object) -> "ScreenAnswerStyle":
        if not isinstance(options, dict):
            return cls()

        def choice(key, choices):
            value = options.get(key)
            return value if isinstance(value, str) and value in choices else choices[0]

        def color(key):
            value = options.get(key)
            return value if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else None

        anchor = options.get("anchor")
        valid_anchor = (
            isinstance(anchor, list) and len(anchor) == 2
            and all(type(value) in (int, float) and 0 <= value <= 1 for value in anchor)
        )
        duration = options.get("duration_seconds")
        valid_duration = (
            type(duration) in (int, float)
            and MIN_SCREEN_ANSWER_DURATION <= duration <= MAX_SCREEN_ANSWER_DURATION
        )
        return cls(
            duration_seconds=float(duration) if valid_duration else DEFAULT_SCREEN_ANSWER_DURATION,
            shape=choice("shape", SHAPES),
            background=color("background"),
            foreground=color("foreground"),
            position=choice("position", POSITIONS),
            animation=choice("animation", ANIMATIONS),
            anchor=(float(anchor[0]), float(anchor[1])) if valid_anchor else None,
        )


@dataclass(frozen=True, slots=True)
class DrawScreenAnswer:
    text: str
    style: ScreenAnswerStyle


DRAW_SCREEN_ANSWER_NAME = "draw_screen_answer"
DRAW_SCREEN_ANSWER_TOOL = {
    "type": "function",
    "function": {
        "name": DRAW_SCREEN_ANSWER_NAME,
        "description": (
            "Show the final answer as a temporary Munshi overlay on the user's screen. "
            "Use only when the user wants the answer drawn, displayed, or placed on screen. "
            "The text is also saved as the chat reply. This tool does not draw into another app."
        ),
        "parameters": {
            "type": "object",
            "required": ["text"],
            "additionalProperties": False,
            "properties": {
                "text": {"type": "string", "description": "The complete answer to display."},
                "shape": {"type": "string", "enum": list(SHAPES), "default": "squircle"},
                "background": {
                    "type": "string", "description": "Optional card color as #RRGGBB.",
                },
                "foreground": {
                    "type": "string", "description": "Optional text color as #RRGGBB.",
                },
                "position": {"type": "string", "enum": list(POSITIONS), "default": "pointer"},
                "anchor": {
                    "type": "array", "minItems": 2, "maxItems": 2,
                    "items": {"type": "number", "minimum": 0, "maximum": 1},
                    "description": (
                        "Optional [x, y] for the card center, as fractions from the top left "
                        "of the pointer's display. Overrides position."
                    ),
                },
                "animation": {"type": "string", "enum": list(ANIMATIONS), "default": "words"},
                "duration_seconds": {
                    "type": "number",
                    "minimum": MIN_SCREEN_ANSWER_DURATION,
                    "maximum": MAX_SCREEN_ANSWER_DURATION,
                    "default": DEFAULT_SCREEN_ANSWER_DURATION,
                    "description": (
                        "How long the card stays visible after the text reveal finishes, "
                        "in seconds. Omit unless the user requests a duration."
                    ),
                },
            },
        },
    },
}


def read_draw_screen_answer(response: object) -> DrawScreenAnswer | None:
    calls = getattr(response, "tool_calls", None)
    if not isinstance(calls, (tuple, list)):
        return None
    for call in calls:
        if not isinstance(call, dict) or call.get("name") != DRAW_SCREEN_ANSWER_NAME:
            continue
        args = call.get("args")
        if isinstance(args, dict) and isinstance(args.get("text"), str) and args["text"].strip():
            return DrawScreenAnswer(args["text"].strip(), ScreenAnswerStyle.from_options(args))
    return None
