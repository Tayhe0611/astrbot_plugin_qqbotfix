from __future__ import annotations

import unittest
from functools import wraps
from types import SimpleNamespace

from core.bridge import InteractionBridge
from core.registry import InteractionRegistry
from main import is_interaction_bridge_active
from test_bridge import FakeAdapter, FakeClient, QuietLogger, fake_interaction


def install_music_handler(client, handled, *, copy_markers=False):
    # Match music f127eb3 (2026-11-21): own buttons first, then the previous
    # handler captured in a positional default. No AstrBot/BotPy dependency.
    previous_handler = getattr(client, "on_interaction_create", None)

    async def on_interaction_create(interaction, previous_handler=previous_handler):
        if (interaction.data.resolved.button_data or "").startswith("music:"):
            handled.append(interaction.id)
            await client.api.on_interaction_result(interaction.id, 0)
            return
        if previous_handler is not None:
            await previous_handler(interaction)

    if copy_markers and previous_handler is not None:
        on_interaction_create = wraps(previous_handler)(on_interaction_create)
    client.on_interaction_create = on_interaction_create
    return on_interaction_create


def context_for(adapter):
    return SimpleNamespace(
        platform_manager=SimpleNamespace(platform_insts=[adapter])
    )


async def click(client, interaction_id, token):
    await client.ws_dispatch("interaction_create", fake_interaction(
        interaction_id=interaction_id, button_data=token
    ))


class MusicChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_music_both_orders_repeat_install_unload_and_reload(self):
        for adapter_name in ("qq_official", "qq_official_webhook"):
            for music_first in (True, False):
                for copy_markers in (False, True):
                    with self.subTest(adapter=adapter_name, music_first=music_first,
                                      copy_markers=copy_markers):
                        client = FakeClient()
                        adapter = FakeAdapter(adapter_name, client)
                        context = context_for(adapter)
                        baseline_calls, menu_calls, music_calls = [], [], []

                        async def baseline(interaction):
                            baseline_calls.append(interaction.id)

                        client.on_interaction_create = baseline
                        registry = InteractionRegistry()
                        for token in ("route:test", "skland:account"):
                            registry.register(
                                platform_ids={"qq-1"}, button_data=token,
                                handler=lambda ctx: menu_calls.append(ctx.interaction.id),
                            )
                        bridge = InteractionBridge(registry, logger=QuietLogger())
                        if music_first:
                            music = install_music_handler(
                                client, music_calls, copy_markers=copy_markers
                            )
                        self.assertTrue(bridge.patch_adapter(adapter, {"qq-1"}))
                        if not music_first:
                            music = install_music_handler(
                                client, music_calls, copy_markers=copy_markers
                            )
                        callback = client.on_interaction_create
                        for _ in range(3):
                            self.assertTrue(bridge.patch_adapter(adapter, {"qq-1"}))
                            self.assertIs(client.on_interaction_create, callback)
                        self.assertTrue(is_interaction_bridge_active(context, "qq-1"))
                        await click(client, "cs", "route:test")
                        await click(client, "skland", "skland:account")
                        await click(client, "song", "music:select:1")
                        await click(client, "unknown", "other")
                        self.assertEqual(menu_calls, ["cs", "skland"])
                        self.assertEqual(music_calls, ["song"])
                        self.assertEqual(baseline_calls, ["unknown"])
                        self.assertEqual(client.api.acks, [
                            ("cs", 0), ("skland", 0), ("song", 0)
                        ])
                        self.assertEqual(client.api.attempts, 3)

                        bridge.unpatch_all()
                        self.assertIs(client.on_interaction_create, music)
                        self.assertFalse(bridge.is_active("qq-1"))
                        self.assertFalse(is_interaction_bridge_active(context, "qq-1"))
                        await click(client, "after-menu", "route:test")
                        await click(client, "after-song", "music:select:2")
                        await click(client, "after-unknown", "other")
                        self.assertEqual(menu_calls, ["cs", "skland"])
                        self.assertEqual(music_calls, ["song", "after-song"])
                        self.assertEqual(baseline_calls, [
                            "unknown", "after-menu", "after-unknown"
                        ])
                        self.assertEqual(client.api.attempts, 4)

                        reloaded_calls = []
                        new_registry = InteractionRegistry()
                        new_registry.register(
                            platform_ids={"qq-1"}, button_data="route:test",
                            handler=lambda ctx: reloaded_calls.append(ctx.interaction.id),
                        )
                        reloaded = InteractionBridge(new_registry, logger=QuietLogger())
                        self.assertTrue(reloaded.patch_adapter(adapter, {"qq-1"}))
                        self.assertTrue(is_interaction_bridge_active(context, "qq-1"))
                        await click(client, "reloaded-menu", "route:test")
                        await click(client, "reloaded-song", "music:select:3")
                        await click(client, "reloaded-unknown", "other")
                        self.assertEqual(reloaded_calls, ["reloaded-menu"])
                        self.assertEqual(menu_calls, ["cs", "skland"])
                        self.assertEqual(music_calls, [
                            "song", "after-song", "reloaded-song"
                        ])
                        self.assertEqual(baseline_calls, [
                            "unknown", "after-menu", "after-unknown", "reloaded-unknown"
                        ])
                        self.assertEqual(client.api.acks[-2:], [
                            ("reloaded-menu", 0), ("reloaded-song", 0)
                        ])
                        self.assertEqual(client.api.attempts, 6)
                        reloaded.unpatch_all()
                        self.assertIs(client.on_interaction_create, music)
                        self.assertFalse(is_interaction_bridge_active(context, "qq-1"))

    async def test_music_chains_are_isolated_per_client(self):
        registry = InteractionRegistry()
        handled = []
        registry.register(
            platform_ids={"qq-1", "qq-2"}, button_data="route:test",
            handler=lambda ctx: handled.append(ctx.platform_id),
        )
        bridge = InteractionBridge(registry, logger=QuietLogger())
        clients = [FakeClient(), FakeClient()]
        songs = [[], []]
        for i, client in enumerate(clients):
            install_music_handler(client, songs[i])
            adapter = FakeAdapter("qq_official", client, f"qq-{i + 1}")
            self.assertTrue(bridge.patch_adapter(adapter, {"qq-1", "qq-2"}))
        for client in clients:
            await click(client, "menu", "route:test")
            await click(client, "song", "music:select:1")
        self.assertEqual(handled, ["qq-1", "qq-2"])
        self.assertEqual(songs, [["song"], ["song"]])
        for client in clients:
            self.assertEqual(client.api.acks, [("menu", 0), ("song", 0)])
        bridge.unpatch_all()

    async def test_other_bridge_for_same_platform_does_not_prove_own_mount(self):
        client = FakeClient()
        adapter = FakeAdapter("qq_official_webhook", client)
        bridge = InteractionBridge(InteractionRegistry(), logger=QuietLogger())
        self.assertTrue(bridge.patch_adapter(adapter, {"qq-1"}))
        replacement = InteractionBridge(InteractionRegistry(), logger=QuietLogger())
        self.assertTrue(replacement.patch_adapter(adapter, {"qq-1"}))
        self.assertFalse(bridge.patch_adapter(adapter, {"qq-1"}))
        self.assertFalse(bridge.is_active("qq-1"))
        self.assertTrue(replacement.is_active("qq-1"))
        bridge.unpatch_all()
        self.assertTrue(replacement.is_active("qq-1"))
        replacement.unpatch_all()

    async def test_bridge_from_old_client_does_not_activate_new_client(self):
        old_client, new_client = FakeClient(), FakeClient()
        old_adapter = FakeAdapter("qq_official_webhook", old_client)
        new_adapter = FakeAdapter("qq_official_webhook", new_client)
        bridge = InteractionBridge(InteractionRegistry(), logger=QuietLogger())
        self.assertTrue(bridge.patch_adapter(old_adapter, {"qq-1"}))
        new_client.on_interaction_create = old_client.on_interaction_create
        self.assertTrue(is_interaction_bridge_active(context_for(old_adapter), "qq-1"))
        self.assertFalse(is_interaction_bridge_active(context_for(new_adapter), "qq-1"))
        replacement = InteractionBridge(InteractionRegistry(), logger=QuietLogger())
        self.assertFalse(replacement.patch_adapter(new_adapter, {"qq-1"}))
        self.assertTrue(bridge.is_active("qq-1"))
        bridge.unpatch_all()


    async def test_music_wrapper_cannot_hide_foreign_platform_or_client(self):
        for cross_client in (False, True):
            for copy_markers in (False, True):
                with self.subTest(cross_client=cross_client, copy_markers=copy_markers):
                    handled = []
                    registry = InteractionRegistry()
                    registry.register(
                        platform_ids={"qq-1"}, button_data="route:test",
                        handler=lambda ctx: handled.append(ctx.platform_id),
                    )
                    old_client = FakeClient()
                    old_adapter = FakeAdapter("qq_official_webhook", old_client, "qq-1")
                    old_bridge = InteractionBridge(registry, logger=QuietLogger())
                    self.assertTrue(old_bridge.patch_adapter(old_adapter, {"qq-1"}))
                    music = install_music_handler(old_client, [], copy_markers=copy_markers)
                    target = FakeClient() if cross_client else old_client
                    target.on_interaction_create = music
                    target_id = "qq-1" if cross_client else "qq-2"
                    target_adapter = FakeAdapter("qq_official_webhook", target, target_id)
                    replacement = InteractionBridge(InteractionRegistry(), logger=QuietLogger())
                    self.assertFalse(replacement.patch_adapter(target_adapter, {target_id}))
                    self.assertIs(target.on_interaction_create, music)
                    self.assertIs(old_client.on_interaction_create, music)
                    self.assertTrue(old_bridge.is_active("qq-1"))
                    self.assertFalse(replacement.is_active(target_id))
                    await click(old_client, "original-menu", "route:test")
                    self.assertEqual(handled, ["qq-1"])
                    self.assertEqual(old_client.api.acks, [("original-menu", 0)])
                    if cross_client:
                        self.assertEqual(target.api.attempts, 0)
                    old_bridge.unpatch_all()

    async def test_claimed_errors_do_not_forward_to_original_callback(self):
        for failure in ("missing-id", "ack-error", "handler-error"):
            with self.subTest(failure=failure):
                forwarded = []

                async def fallback(interaction):
                    forwarded.append(interaction.id)

                async def handler(_ctx):
                    if failure == "handler-error":
                        raise RuntimeError("route handler failed")

                client = FakeClient()
                client.on_interaction_create = fallback
                if failure == "ack-error":
                    client.api.error = RuntimeError("ack failed")
                registry = InteractionRegistry()
                registry.register(
                    platform_ids={"qq-1"}, button_data="route:test", handler=handler
                )
                bridge = InteractionBridge(registry, logger=QuietLogger())
                adapter = FakeAdapter("qq_official_webhook", client)
                self.assertTrue(bridge.patch_adapter(adapter, {"qq-1"}))
                await click(client, "" if failure == "missing-id" else "menu", "route:test")
                self.assertEqual(forwarded, [])
                self.assertEqual(client.api.attempts, 0 if failure == "missing-id" else 1)
                self.assertEqual(client.api.acks,
                                 [("menu", 0)] if failure == "handler-error" else [])
                bridge.unpatch_all()


if __name__ == "__main__":
    unittest.main()
