"""Persist queued requests and the main composer state."""

import base64
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict

from desktop_agent.domain.screen_capture import CapturedScreen
from desktop_agent.domain.voice_request import PointerWindowContext


def save_pending(path, controller, response):
    items = []
    for ident, text in controller._queued_text_requests:
        selection = controller._queued_selections.get(ident)
        entry = {"id": ident, "text": text, "models": controller._queued_models.get(ident, {}),
                 "floating": ident in controller._floating_text_ids}
        if selection is not None:
            rectangle, window, (context, images) = selection
            records = []
            for image in images:
                record = asdict(image)
                record["image_bytes"] = base64.b64encode(image.image_bytes).decode("ascii")
                records.append(record)
            entry["selection"] = {"rectangle": rectangle, "window": asdict(window),
                                  "context": context, "images": records}
        items.append(entry)
    payload = json.dumps(
        {
            "queue": items,
            "chat_draft": response.request_input.toPlainText(),
            "composer_models": response.model_overrides(),
        },
        ensure_ascii=False,
    )
    with closing(sqlite3.connect(path)) as db:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS pending_state (id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO pending_state (id, payload) VALUES (1, ?)", (payload,))


def load_pending(path, controller, response):
    if not path.exists():
        return
    with closing(sqlite3.connect(path)) as db:
        row = db.execute("SELECT payload FROM pending_state WHERE id = 1").fetchone()
    if row is None:
        return
    payload = json.loads(row[0])
    items, selections, models, floating = [], {}, {}, set()
    for entry in payload["queue"]:
        ident = entry["id"]
        items.append((ident, entry["text"]))
        models[ident] = entry["models"]
        if entry["floating"]:
            floating.add(ident)
        selection = entry.get("selection")
        if selection:
            win = selection["window"]
            window = PointerWindowContext(tuple(win["point"]), tuple(win["identity"]))
            images = []
            for record in selection["images"]:
                record["image_bytes"] = base64.b64decode(record["image_bytes"], validate=True)
                if record["screen_bounds"] is not None:
                    record["screen_bounds"] = tuple(record["screen_bounds"])
                images.append(CapturedScreen(**record))
            selections[ident] = (tuple(selection["rectangle"]), window, (selection["context"], tuple(images)))
    controller._queued_text_requests = items
    controller._queued_selections = selections
    controller._queued_models = models
    controller._floating_text_ids = floating
    controller._auto_run_queue = False
    response.request_input.setPlainText(payload["chat_draft"])
    response.restore_model_overrides(payload.get("composer_models", {}))
    controller._sync_request_ui()
