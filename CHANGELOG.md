# Changelog

## 0.8.0 — 2026-12-15

- **Every write is read back and reported:** `async_write`, raw writes,
  `unlock_service` and "stop all functions" read the register(s) after writing
  and fire `jablotron_futura_modbus_written` once per register, however it
  ends and before any error reaches the caller, with an `outcome`: `applied`,
  `not_applied`, `no_answer` or `refused`. A write the unit did not take now
  raises a translated error (`write_not_applied`, `write_failed`,
  `write_refused`) instead of whatever the client raised. A countdown timer may
  read back up to 5 s lower than written; everything else compares the raw
  words exactly. Codes and passwords are reported without their values and
  judged by the acknowledgement alone. The last 20 writes are kept in the
  diagnostics.
- **Last successful read:** a diagnostic timestamp sensor that moves on every
  poll that read the unit. The unit keeps its last readings through a timeout,
  so nothing else shows whether it still answers.
