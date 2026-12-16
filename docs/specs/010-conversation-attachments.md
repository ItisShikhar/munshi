# 010 - Future conversation attachments

Status: design constraints only. Clipboard handling, attachments, object storage,
and attachment migration are not implemented.

## Existing foundation

Messages have stable UUIDs in both SQLite and PostgreSQL, exposed by the
`ConversationStore.message_records` interface. The SQLite-to-PostgreSQL
transfer preserves these IDs and message ordering. Existing text-only interfaces
remain available. No file is uploaded or attached by this design.

## Requirements for a later implementation

- Give each attachment its own stable ID and associate it with a message ID.
  A message can have multiple attachments; keep their display order. Do not
  overload message text with encoded images or filesystem paths.
- Store metadata separately from bytes. At minimum record the message and
  attachment IDs, filename for display, validated media type, byte size,
  content checksum, creation time and storage reference. Treat the original
  filename as untrusted display text, never as a destination path.
- Copy pasted content into application-managed storage before acknowledging a
  successful attach. Source clipboard files can move or disappear. Use generated
  storage keys and prevent traversal, collisions and unintended overwrites.
- Preserve the same local-first behavior and user control over online storage.
  Remote storage must derive the owner from authenticated server-side identity
  and enforce authorization for both metadata and file bytes. Do not treat a
  client-provided user ID or an opaque URL as authorization.
- Define file-size and media-type limits, validation, failure states, and how
  untrusted or unsupported files are displayed before shipping the feature.
  Never execute pasted files automatically.
- Save message and attachment references consistently. Because database and
  blob operations may not share a transaction, explicitly handle staged uploads,
  retries, orphan cleanup, deletion, and partial failures. Do not delete a file
  still referenced elsewhere. Define retention, backup and privacy behavior.
- Add an explicit versioned schema migration when implementing attachments.
  Upgrade the transfer tool and backup procedure together so referenced bytes,
  metadata, ordering and ownership are verified; never report a complete
  migration if any attachment is missing. Make retries idempotent and preserve
  existing data on conflict or interruption.
- Test multiple attachments, restarts, missing source files, malformed input,
  two-user isolation, deletion, interrupted transfer and recovery against real
  local and online backends. Obtain a real PostgreSQL validation before claiming
  online migration or authorization is production-ready.

## Decisions intentionally deferred

Clipboard UX, supported formats and limits, image thumbnails, local storage
location, remote object-store provider, encryption, retention and user controls
will be chosen when the feature is built. This document is not a commitment to
upload content or a substitute for those decisions.
