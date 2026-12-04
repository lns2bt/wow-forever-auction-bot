import logging

from .admin_store import MAX_REQUESTS, WINDOWS, AdminStore, StoreUnavailable
from .discord_http import parse_discord_id, private_reply

MANAGE_SERVER = (1 << 5) | (1 << 3)
AH_CHANNEL_TYPES = (0, 5, 15, 16)  # Text, announcement, forum, media.
SCOPES = {"ah": "AH channel", "server": "Rest of server"}
OUTSIDE_MODES = {"private": "Private replies", "off": "Disabled"}
STORAGE_ERROR = "Auction House settings are temporarily unavailable. Try again shortly."

log = logging.getLogger(__name__)

ADMIN_COMMAND = {
    "type": 1,
    "name": "ah-admin",
    "description": "Manage the Auction House bot for this server.",
    "default_member_permissions": str(1 << 5),
    "options": [
        {"type": 1, "name": "status", "description": "Show the AH channel, limits and exemptions."},
        {
            "type": 1,
            "name": "channel",
            "description": "Set the public auction house channel and its threads.",
            "options": [
                {
                    "type": 7,
                    "name": "channel",
                    "description": "Auction house channel",
                    "channel_types": list(AH_CHANNEL_TYPES),
                    "required": True,
                }
            ],
        },
        {
            "type": 1,
            "name": "limit",
            "description": "Change the quota or rolling window in one part of the server.",
            "options": [
                {
                    "type": 3,
                    "name": "scope",
                    "description": "Where the limit applies",
                    "required": True,
                    "choices": [{"name": label, "value": key} for key, label in SCOPES.items()],
                },
                {
                    "type": 4,
                    "name": "requests",
                    "description": "Maximum /price requests per member in the window",
                    "min_value": 1,
                    "max_value": MAX_REQUESTS,
                },
                {
                    "type": 4,
                    "name": "period",
                    "description": "Rolling time window",
                    "choices": [
                        {"name": label, "value": value} for value, label in WINDOWS.items()
                    ],
                },
            ],
        },
        {
            "type": 1,
            "name": "outside",
            "description": "Allow private replies elsewhere, or restrict /price to the AH channel.",
            "options": [
                {
                    "type": 3,
                    "name": "mode",
                    "description": "How /price works outside the AH channel",
                    "required": True,
                    "choices": [
                        {"name": label, "value": key} for key, label in OUTSIDE_MODES.items()
                    ],
                }
            ],
        },
        {
            "type": 1,
            "name": "exempt",
            "description": "Set an optional role that bypasses quotas, or leave it blank to clear it.",
            "options": [
                {
                    "type": 8,
                    "name": "role",
                    "description": "Role exempt from /price quotas",
                }
            ],
        },
    ],
}


def can_manage_server(payload: dict) -> bool:
    permissions = (payload.get("member") or {}).get("permissions")
    return (
        isinstance(permissions, str)
        and permissions.isdecimal()
        and bool(int(permissions) & MANAGE_SERVER)
    )


async def admin_reply(
    payload: dict, guild_id: str, fallback_channel: str | None, store: AdminStore | None
) -> dict:
    if not can_manage_server(payload):
        return private_reply("You need the Manage Server permission to use `/ah-admin`.")
    if store is None:
        return private_reply(
            "The bot owner needs to configure Redis before `/ah-admin` can be used."
        )

    data = payload["data"]
    try:
        (subcommand,) = data["options"]
        action = subcommand["name"]
        options = {option["name"]: option["value"] for option in subcommand.get("options", [])}
        if action == "status":
            settings = await store.settings(guild_id, fallback_channel)
            return private_reply(status_message(settings))
        changes, confirmation = admin_changes(action, options, data.get("resolved") or {}, guild_id)
        await store.update(guild_id, changes)
        return private_reply(confirmation)
    except StoreUnavailable as exc:
        log.warning("Admin settings unavailable: %s", exc)
        return private_reply(STORAGE_ERROR)
    except (KeyError, TypeError):
        return private_reply("Invalid admin command options.")
    except ValueError as exc:
        return private_reply(str(exc))


def admin_changes(action: str, options: dict, resolved: dict, guild_id: str) -> tuple[dict, str]:
    if action == "channel":
        channel = parse_discord_id(options["channel"], "channel")
        selected = resolved.get("channels", {}).get(channel, {})
        if selected.get("type") not in AH_CHANNEL_TYPES:
            raise ValueError("Choose a text, announcement, forum, or media channel in this server.")
        return {"channel": channel}, f"AH channel set to <#{channel}> and its threads."
    if action == "limit":
        scope = options.get("scope")
        if scope not in SCOPES:
            raise ValueError("Choose the AH channel or the rest of the server.")
        changes = {}
        summary = []
        if "requests" in options:
            limit = options["requests"]
            if type(limit) is not int or not 1 <= limit <= MAX_REQUESTS:
                raise ValueError(f"Choose between 1 and {MAX_REQUESTS} requests.")
            changes[f"{scope}_limit"] = str(limit)
            summary.append(f"**{limit}** requests per member")
        if "period" in options:
            period = options["period"]
            if type(period) is not int or period not in WINDOWS:
                raise ValueError("Choose 30m, 1h, 4h, or 24h.")
            changes[f"{scope}_window"] = str(period)
            summary.append(f"rolling **{WINDOWS[period]}** window")
        if not changes:
            raise ValueError("Set a request limit, a period, or both.")
        return changes, f"{SCOPES[scope]} updated: {' · '.join(summary)}."
    if action == "outside":
        mode = options.get("mode")
        if mode not in OUTSIDE_MODES:
            raise ValueError("Choose private replies or disable `/price` outside the AH channel.")
        return {"outside": mode}, f"Outside the AH channel: **{OUTSIDE_MODES[mode]}**."
    if action == "exempt":
        if "role" not in options:
            return {"exempt_role": ""}, "The quota exemption role was cleared."
        role = parse_discord_id(options["role"], "role")
        if role == guild_id or role not in resolved.get("roles", {}):
            raise ValueError("Choose a role from this server other than @everyone.")
        return {"exempt_role": role}, f"<@&{role}> is now exempt from `/price` quotas."
    raise ValueError("Unknown admin command.")


def status_message(settings: dict[str, str]) -> str:
    channel = f"<#{settings['channel']}>" if settings["channel"] else "Not set"
    role = f"<@&{settings['exempt_role']}>" if settings["exempt_role"] else "None"
    lines = [f"**Auction House settings**\nAH channel: {channel}"]
    for scope, label in SCOPES.items():
        window = WINDOWS[int(settings[f"{scope}_window"])]
        lines.append(f"{label}: **{settings[f'{scope}_limit']} / {window}** per member")
    lines.append(f"Outside the AH channel: **{OUTSIDE_MODES[settings['outside']]}**")
    lines.append(f"Exempt role: {role} · Manage Server members are always exempt")
    return "\n".join(lines)
