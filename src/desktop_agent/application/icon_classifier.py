"""Classify tight UI glyph crops using a small set of shape templates."""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw

_SIZE = 32
_MIN_SIMILARITY = 0.78
_MIN_MARGIN = 0.09

# Original glyph silhouettes on a 32-pixel canvas. Keep variants under one label.
_GLYPHS = (
    ("play", "polygon:9,5 26,16 9,27"),
    ("pause", "rect:8,5 13,27;rect:19,5 24,27"),
    ("stop", "rect:7,7 25,25"),
    ("next track", "polygon:5,5 22,16 5,27;rect:24,5 27,27"),
    ("previous track", "polygon:27,5 10,16 27,27;rect:5,5 8,27"),
    ("fast forward", "polygon:4,6 16,16 4,26;polygon:17,6 29,16 17,26"),
    ("rewind", "polygon:28,6 16,16 28,26;polygon:15,6 3,16 15,26"),
    ("add", "line:5,16 27,16;line:16,5 16,27"),
    ("minimize", "line:5,16 27,16"),
    ("close", "line:8,8 24,24;line:24,8 8,24"),
    ("check", "line:5,16 12,23 27,8"),
    ("back chevron", "line:21,6 11,16 21,26"),
    ("forward chevron", "line:11,6 21,16 11,26"),
    ("expand", "line:6,11 16,21 26,11"),
    ("collapse", "line:6,21 16,11 26,21"),
    ("back arrow", "line:24,16 6,16 14,8;line:6,16 14,24"),
    ("forward arrow", "line:8,16 26,16 18,8;line:26,16 18,24"),
    ("menu", "line:5,8 27,8;line:5,16 27,16;line:5,24 27,24"),
    ("more horizontal", "dot:5,13 11,19;dot:13,13 19,19;dot:21,13 27,19"),
    ("more vertical", "dot:13,5 19,11;dot:13,13 19,19;dot:13,21 19,27"),
    ("search", "ring:5,5 20,20;line:18,18 26,26"),
    ("maximize", "outline:6,6 26,26"),
    ("restore window", "outline:5,11 21,27;line:11,8 11,5 27,5 27,21 24,21"),
    ("grid", "rect:6,6 13,13;rect:19,6 26,13;rect:6,19 13,26;rect:19,19 26,26"),
    ("download", "line:16,4 16,19;line:9,12 16,19 23,12;line:5,22 5,26 27,26 27,22"),
    ("upload", "line:16,19 16,4;line:9,11 16,4 23,11;line:5,22 5,26 27,26 27,22"),
    ("filter", "line:5,6 27,6 19,16 19,24 13,27 13,16 5,6"),
    ("home", "line:4,15 16,5 28,15;line:8,13 8,26 24,26 24,13"),
    ("edit", "polygon:5,27 7,20 22,5 27,10 12,25"),
)


@dataclass(frozen=True, slots=True)
class IconMatch:
    label: str
    similarity: float
    bounds: tuple[int, int, int, int]
    alternatives: tuple[tuple[str, float], ...] = ()


def _normalize(mask: np.ndarray) -> np.ndarray:
    """Fit a glyph to a fixed canvas while preserving aspect ratio."""
    height, width = mask.shape
    scale = _SIZE / max(width, height)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    with Image.fromarray(mask.astype(np.uint8) * 255) as source:
        with source.resize(size, Image.Resampling.BILINEAR) as resized:
            glyph = np.asarray(resized) >= 128
    x, y = (_SIZE - size[0]) // 2, (_SIZE - size[1]) // 2
    result = np.zeros((_SIZE, _SIZE), dtype=bool)
    result[y : y + size[1], x : x + size[0]] = glyph
    return result


@lru_cache(maxsize=1)
def _templates() -> tuple[tuple[str, ...], np.ndarray, np.ndarray]:
    labels, vectors = [], []
    for label, commands in _GLYPHS:
        with Image.new("L", (_SIZE, _SIZE)) as canvas:
            for width in (2, 3, 4):
                canvas.paste(0, (0, 0, _SIZE, _SIZE))
                draw = ImageDraw.Draw(canvas)
                for command in commands.split(";"):
                    shape, coordinates = command.split(":")
                    points = [tuple(map(int, point.split(","))) for point in coordinates.split()]
                    if shape in {"line", "outline", "ring"}:
                        stroke = {
                            "line": draw.line,
                            "outline": draw.rectangle,
                            "ring": draw.ellipse,
                        }[shape]
                        stroke(points, 255, width=width)
                    else:
                        fill = {
                            "rect": draw.rectangle,
                            "dot": draw.ellipse,
                            "polygon": draw.polygon,
                        }
                        fill[shape](points, fill=255)
                x1, y1, x2, y2 = canvas.getbbox()
                vectors.append(_normalize(np.asarray(canvas)[y1:y2, x1:x2] != 0).ravel())
                labels.append(label)
    matrix = np.asarray(vectors, dtype=np.int16)
    return tuple(labels), matrix, matrix.sum(axis=1)


class TemplateIconClassifier:
    """Recognize a clean light or dark glyph and abstain on weak or tied matches."""

    backend = "glyph_templates"

    def classify(self, image: Image.Image) -> IconMatch | None:
        if min(image.size) < 6 or max(image.size) > 128:
            return None
        with image.convert("L") as gray:
            pixels = np.asarray(gray, dtype=np.int16)
        border = np.concatenate((pixels[0], pixels[-1], pixels[1:-1, 0], pixels[1:-1, -1]))
        # The crop must provide a reasonably uniform reference around the glyph.
        if np.percentile(border, 75) - np.percentile(border, 25) > 40:
            return None
        delta = pixels - np.median(border)
        labels, templates, areas = _templates()
        matches = {}
        for polarity in (1, -1):
            contrast = delta * polarity
            for threshold in (36, 64):
                mask = contrast >= threshold
                rows, columns = np.nonzero(mask)
                if rows.size < 8 or rows.size > pixels.size * 0.60:
                    continue
                x1, y1, x2, y2 = columns.min(), rows.min(), columns.max() + 1, rows.max() + 1
                if x1 == 0 or y1 == 0 or x2 == image.width or y2 == image.height:
                    continue
                vector = _normalize(mask[y1:y2, x1:x2]).ravel().astype(np.int16)
                intersection = templates @ vector
                scores = intersection / np.maximum(1, areas + vector.sum() - intersection)
                for label, score in zip(labels, scores, strict=True):
                    if score > matches.get(label, (0.0, ()))[0]:
                        matches[label] = (float(score), (int(x1), int(y1), int(x2), int(y2)))
        ranked = sorted(matches, key=lambda label: matches[label][0], reverse=True)
        if not ranked:
            return None
        label = ranked[0]
        score, bounds = matches[label]
        runner_up = matches[ranked[1]][0] if len(ranked) > 1 else 0.0
        if score < _MIN_SIMILARITY or score - runner_up < _MIN_MARGIN:
            return None
        return IconMatch(label, round(score, 3), bounds)
