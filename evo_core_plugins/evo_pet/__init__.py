"""The core plugin evo-pet: a channel of kind ``evo-pet`` that sends decisions and notices to a member's own evo-pet
relay as evo-pet/1 notes, takes answers back on a signed webhook, and bridges group and direct chats to the pet
(``docs/evo-pet-plugin.md``)."""

import base64

from evo_agents.hub.server import core_plugin_api as hub

API = (1, 11)
# Direct chats bridge from API 1.12 on; API stays the release-wide version python -m evo_core_plugins api checks.
DIRECT_CHATS_API = (1, 12)
LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="12" fill="#7C5CFA"/>'
    '<circle cx="8.5" cy="11" r="1.6" fill="#fff"/><circle cx="15.5" cy="11" r="1.6" fill="#fff"/>'
    '<path d="M8 15.5c2.2 1.8 5.8 1.8 8 0" stroke="#fff" stroke-width="1.6" fill="none" stroke-linecap="round"/>'
    '<path d="M5 8l2-4 3 3M19 8l-2-4-3 3" stroke="#fff" stroke-width="1.4" fill="none" stroke-linejoin="round"/>'
    "</svg>"
)
ICON = "data:image/svg+xml;base64," + base64.b64encode(LOGO_SVG.encode()).decode()
SERVER = "evo_core_plugins.evo_pet.server"
BRIDGE = "evo_core_plugins.evo_pet.bridge"

MANIFEST = {
    "id": "evo-pet",
    "version": "1.0.0",
    "publisher": "evo-agents",
    "tier": "core",
    "name": "evo-pet",
    "description": "The hub's evo-pet channel: members link their own pet and answer decisions and chat from it.",
    "engines": {"evo-agents": ">=0.23.1"},
    "plugin_api": 1,
    "permissions": ["chats:read", "chats:write"],
    "contributes": {
        "channels": [{"name": "evo-pet", "title": "evo-pet", "icon": ICON, "python": f"{SERVER}:EvoPetChannel"}],
        "routes": [
            {"name": "me", "title": "A member's evo-pet", "python": f"{SERVER}:me_router", "prefix": ""},
            {
                "name": "relay",
                "title": "The relay's link and webhook",
                "python": f"{SERVER}:relay_router",
                "prefix": "",
            },
            {"name": "bridges", "title": "A member's bridged chats", "python": f"{BRIDGE}:router", "prefix": ""},
        ],
        "events": [{"name": "bridge", "on": ["chat.bridge"], "python": f"{BRIDGE}:on_chat_bridge"}],
    },
}


def manifest() -> dict:
    hub.require(*API)
    hub.require(*DIRECT_CHATS_API)
    return MANIFEST
