### Resolve OCR ambiguity within the graph

Use the bound `ocr_decision` schema on OCR steps. Branch on `result.decisions.<question_id>.status` (`unique` or `ranked`) and `candidate_id` when actions differ. Inspect the chosen match via `$result` references to `.result.decisions.<question_id>.match.desktop_point.0` and `.1`; confirm its name and role before `sequence_pointer`. Route unresolved decisions and failed inspection to recovery or `visual_fallback`. Never bypass the decision with a raw OCR index; capture fresh OCR after navigation.
