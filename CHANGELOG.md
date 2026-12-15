# Changelog

## 0.8.0 — 2026-12-15

- **Every write is read back and reported:** `async_write`, raw writes,
  `unlock_service`, "stop all functions", `set_away` and `clear_away` read the register(s) after writing
  and fire `jablotron_futura_modbus_written` once per register, however it
  ends and before any error reaches the caller, with an `outcome`: `applied`,
  `not_applied`, `no_answer` or `refused`. A write the unit did not take now
  raises a translated error (`write_not_applied`, `write_failed`,
  `write_refused`) instead of whatever the client raised. A countdown timer may
  read back up to 5 s lower than written; everything else compares the raw
  words exactly. Codes and passwords are reported without their values and
  judged by the acknowledgment alone, and the diagnostics redact their
  registers, decoded and raw. The last 20 writes are kept in the diagnostics. One write runs at a time, so
  two writes to one register cannot read each other's value back as a failure;
  one unanswered read before a write no longer stops it (the event's `old` is
  then null), while a lost connection still does, with nothing sent. The event
  carries the caller's context.
- **Last successful read:** a diagnostic timestamp sensor that moves on every
  poll that read the unit. The unit keeps its last readings through a timeout,
  so nothing else shows whether it still answers.
