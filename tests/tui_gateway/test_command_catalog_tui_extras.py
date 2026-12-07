"""TUI-only commands must be discoverable in the palette, not just runnable when typed in full.

`/relaunch` lives only in the Ink client's own command table, so the gateway's catalog — the
source of the fuzzy hint list — has to carry it as a TUI extra, exactly like `/mouse` and `/logs`.
"""
from tui_gateway.command_discovery import command_catalog, slash_completions


def test_relaunch_is_offered_by_the_catalog():
    cat = command_catalog(load_cfg=dict)

    assert ["/relaunch", "Restart the TUI in place, resuming this session"] in cat["pairs"]
    categories = {c["name"]: c["pairs"] for c in cat["categories"]}
    assert ["/relaunch", "Restart the TUI in place, resuming this session"] in categories["TUI"]


def test_relaunch_is_offered_by_slash_completion():
    items = slash_completions("/rel")["items"]

    assert any(item["text"] == "/relaunch" for item in items)
