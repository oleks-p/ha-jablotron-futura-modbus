"""Diagnostics dump: raw registers plus the decoded view, for bug reports."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .block_planner import describe
from .const import DOMAIN
from .coordinator import FuturaCoordinator
from .registers import REGISTERS

#: Driven by the register map's `secret` flag, so a new code register cannot be
#: forgotten here.
SECRET_KEYS = {reg.key for reg in REGISTERS if reg.secret}

TO_REDACT = {CONF_HOST, "mac_address", "serial_number"} | SECRET_KEYS


def _redacted_raw(data) -> dict[str, list]:
    """Raw words by block, with the words of secret registers masked.

    The decoded `values` are redacted by key, but a block's raw words carry the
    same numbers, and a unit that stores what it is given would show them here.
    """
    secret_at = {
        (reg.table.value, reg.address + i)
        for reg in REGISTERS
        if reg.secret
        for i in range(reg.words)
    }
    out: dict[str, list] = {}
    for key, words in sorted(data.raw.items()):
        table, _, start = key.partition(":")
        out[key] = [
            "**REDACTED**" if (table, int(start) + i) in secret_at else word
            for i, word in enumerate(words)
        ]
    return out


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: FuturaCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "block_plan": describe(coordinator.blocks).splitlines(),
        "values": async_redact_data(dict(data.values), TO_REDACT),
        "flags": dict(data.flags),
        "present": sorted(data.present),
        "topology": data.topology,
        "stale_blocks": data.stale_blocks,
        # Secrets are null in every record, so the log is safe to share.
        "write_log": list(coordinator.write_log),
        "last_successful_read": (
            coordinator.last_success_at.isoformat()
            if coordinator.last_success_at
            else None
        ),
        # Raw words are the most useful thing in a bug report: they let a
        # decoding problem be reproduced without access to the hardware.
        "raw_registers": _redacted_raw(data),
    }
