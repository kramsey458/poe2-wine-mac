#!/usr/bin/env python3
"""Offline synthetic lifecycle checks. No real app, driver, game, display or subprocess."""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import play

ACCOUNT = "sample"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def dxil_log():
    rows = ["PASS compute"] + ["RGBA16F channels=20532928 wrong=0 guard_changes=0"] * 3
    for i in range(79):
        shape = "0 0 1 0" if not i or (i-1) % 26 in (0, 25) else "0 1 0 0"
        rows.extend([f"LABGPU {2*i+1} execute {shape} 10 50 0", f"LABGPU {2*i+2} signal 0 0 0 0 51 60 0"])
    return "\n".join(rows + ["LABEND 158 158"])


class Recipe(unittest.TestCase):
    def test_llvm_builder_is_distinct_from_wine(self):
        with tempfile.TemporaryDirectory(dir=HERE) as temp:
            prefix = Path(temp) / "llvm-local/prefix"
            write(prefix / "lib/libLLVMCore.a", "llvm")
            write(prefix / "include/llvm/Config/llvm-config.h", "llvm")
            self.assertEqual(play.compiler_prefix(prefix), prefix)
            for name in ("drive_c", "system.reg", "dosdevices"):
                write(prefix / name, "wine")
                with self.assertRaises(ValueError):
                    play.compiler_prefix(prefix)
                (prefix / name).unlink()
            fake = Path(temp) / "linked/prefix"
            fake.parent.mkdir()
            fake.symlink_to(prefix)
            with self.assertRaises(ValueError):
                play.compiler_prefix(fake)

    def test_timing_belongs_to_the_scaled_game_only(self):
        root = Path("trial")
        cpu, direct = "DXMT_LAB_INPUT_PACING", "DXMT_LAB_DIRECT_PRESENT"
        with patch.dict(os.environ, {cpu: "1", direct: "adaptive"}):
            for scaled in (True, False):
                for game in (True, False):
                    env = play.environment(root, "tester", scaled, game=game, fights="off")
                    self.assertFalse({cpu, direct} & env.keys())
                    for name in ("responsive", "smooth"):
                        if scaled and game:
                            mode = play.environment(root, "tester", scaled, game=True, timing=name, fights="off")
                            self.assertEqual(mode.pop(cpu), "1")
                            if name == "smooth":
                                self.assertEqual(mode.pop(direct), "adaptive")
                            self.assertEqual(env, mode)
                        else:
                            with self.assertRaises(ValueError):
                                play.environment(root, "tester", scaled, game=game, timing=name)
        with self.assertRaises(ValueError):
            play.environment(root, "tester", True, game=True, timing="off-menu")

    def test_read_tickets_require_an_explicit_game_launch(self):
        key = "POE_WINE_READ_TICKETS"
        with patch.dict(os.environ, {key: "1"}):
            for grid in (False, True):
                base = play.environment(Path("trial"), "tester", grid, game=True)
                self.assertNotIn(key, base)
                trial = play.environment(Path("trial"), "tester", grid, game=True, read_tickets=True)
                self.assertEqual(trial.pop(key), "1")
                self.assertEqual(trial, base)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, read_tickets=True)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, game=True, read_tickets="1")

    def test_batches_do_not_leak_into_probes_or_the_environment(self):
        key, other = "POE_WINE_READY_BATCHES", "POE_WINE_READ_TICKETS"
        with patch.dict(os.environ, {key: "1", other: "1"}):
            for grid in (False, True):
                base = play.environment(Path("trial"), "tester", grid, game=True)
                self.assertNotIn(key, base)
                trial = play.environment(Path("trial"), "tester", grid, game=True, ready_batches=True)
                self.assertEqual(trial.pop(key), "1")
                self.assertNotIn(other, trial)
                self.assertEqual(trial, base)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, ready_batches=True)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, game=True, ready_batches=1)

    def test_early_handoff_is_opt_in_and_game_only(self):
        key = "CA_DISABLE_PRESENT_ON_FINISH"
        with patch.dict(os.environ, {key: "1"}):  # An inherited value must not turn it on.
            for grid in (False, True):
                for timing in ("standard", "responsive", "smooth") if grid else ("standard",):
                    base = play.environment(Path("trial"), "tester", grid, game=True, timing=timing)
                    self.assertNotIn(key, base)
                    trial = play.environment(Path("trial"), "tester", grid, game=True, timing=timing,
                                             early_handoff=True)
                    self.assertEqual(trial.pop(key), "1")
                    self.assertEqual(trial, base)
                self.assertNotIn(key, play.environment(Path("trial"), "tester", grid))
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, early_handoff=True)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, game=True, early_handoff="1")

    def test_recorded_options_hold_switches_only(self):
        path = Path("/Users/tester/secret/Logs/Passes-1.bin")
        make = lambda **kw: play.options(play.environment(Path("/Users/tester/secret"), "tester", True, game=True, passes=path, **kw))
        plain, trial = make().split(), make(early_handoff=True).split()
        self.assertEqual(set(trial) - set(plain), {"CA_DISABLE_PRESENT_ON_FINISH=1"})
        self.assertLess(set(plain), set(trial))
        for item in ("DXMT_LAB_BUFFER_GROUPS=1", "DXMT_LAB_HITCHES=all", "POE_WINE_PIXEL_GRID=76/47"):
            self.assertIn(item, plain)
        self.assertNotRegex(" ".join(trial), "tester|secret|DXMT_LAB_PASSES")
        modes = [("standard", "responsive", "smooth"), play.SHADERS, play.FILTERS, play.TEXTURES]
        for timing, shaders, image, textures in itertools.product(*modes):  # No menu choice may block a recording.
            line = make(timing=timing, shaders=shaders, image_filter=image, textures=textures, read_tickets=True, ready_batches=True)
            self.assertRegex(line, r"^[\w./= -]+$")  # What passes.py accepts.
        for value in ("a b", "a\nLABRUN", "/Users/tester/a/long/path", ""):
            with self.assertRaises(ValueError):
                play.options({"DXMT_LAB_X": value})

    def test_hitches_are_opt_in_and_game_only(self):
        key = "DXMT_LAB_HITCHES"
        with patch.dict(os.environ, {key: "all"}):
            for grid in (True, False):
                base = play.environment(Path("trial"), "tester", grid, game=True)
                self.assertNotIn(key, base)
                traced = play.environment(Path("trial"), "tester", grid, game=True, hitches=True)
                self.assertEqual(traced.pop(key), "1")
                self.assertEqual(traced, base)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, hitches=True)
                with self.assertRaises(ValueError):
                    play.environment(Path("trial"), "tester", grid, game=True, hitches="all")

    def test_pass_capture_is_opt_in_and_shares_every_ticket(self):
        keys, path = ("DXMT_LAB_HITCHES", "DXMT_LAB_PASSES", "DXMT_LAB_STALLS"), Path("/trial/Logs/Passes-1.bin")
        with patch.dict(os.environ, dict.fromkeys((*keys, "DXMT_LAB_PASSES_RULE"), "1")):
            for grid in (True, False):
                base = play.environment(Path("trial"), "tester", grid, game=True)
                self.assertFalse({*keys, "DXMT_LAB_PASSES_RULE"} & base.keys())
                for hitches in (True, False):
                    traced = play.environment(Path("trial"), "tester", grid, game=True, hitches=hitches, passes=path)
                    self.assertEqual([traced.pop(k) for k in keys], ["all", str(path), "/trial/Logs/Stalls-1.bin"])
                    self.assertEqual(traced, base)
                for options in (dict(passes=path), dict(game=True, passes=True), dict(game=True, passes=Path("near"))):
                    with self.assertRaises(ValueError):
                        play.environment(Path("trial"), "tester", grid, **options)

    def test_shader_reuse_must_be_enabled_for_the_game_explicitly(self):
        key = "DXMT_LAB_STAGE_CACHE"
        with patch.dict(os.environ, {key: "reuse"}):
            for scaled in (False, True):
                for game in (False, True):
                    base = play.environment(Path("trial"), "tester", scaled, game=game, fights="off")
                    self.assertNotIn(key, base)
                    for mode in ("reuse", "verify", "unexpected"):
                        if game and mode != "unexpected":
                            selected = play.environment(Path("trial"), "tester", scaled, game=True, shaders=mode, fights="off")
                            self.assertEqual(selected.pop(key), mode)
                            self.assertEqual(base, selected)
                        else:
                            with self.assertRaises(ValueError):
                                play.environment(Path("trial"), "tester", scaled, game=game, shaders=mode)

    def test_parallel_translation_is_opt_in_and_independent_of_cache(self):
        pair, log, cache = "DXMT_LAB_PARALLEL_STAGES", "DXMT_LAB_PAIR_LOG", "DXMT_LAB_STAGE_CACHE"
        with patch.dict(os.environ, {pair: "1", log: "1", cache: "verify"}):
            for scaled in (False, True):
                for mode in play.SHADERS:
                    env = play.environment(Path("trial"), "tester", scaled, game=True, shaders=mode)
                    self.assertNotIn(log, env)
                    self.assertEqual(env.get(pair), "1" if mode in ("parallel", "reuse-parallel") else None)
                    expected = {"reuse": "reuse", "verify": "verify", "reuse-parallel": "reuse"}.get(mode)
                    self.assertEqual(env.get(cache), expected)
                    if mode != "off":
                        with self.assertRaises(ValueError):
                            play.environment(Path("trial"), "tester", scaled, shaders=mode)

    def test_texture_options_are_explicit_and_game_only(self):
        names = ("DXMT_LAB_LAYOUT", "DXMT_LAB_MIP_TRACKERS")
        with patch.dict(os.environ, {k: "reuse" for k in names}):
            for mode in ("off", "reuse", "verify"):
                base = play.environment(Path("trial"), "tester", True, game=True)
                for name in names:
                    self.assertNotIn(name, base)
                active = play.environment(Path("trial"), "tester", True, game=True, textures=mode)
                if mode != "off":
                    for name in names:
                        self.assertEqual(active.pop(name), mode)
                    with self.assertRaises(ValueError):
                        play.environment(Path("trial"), "tester", True, textures=mode)
                self.assertEqual(active, base)
            with self.assertRaises(ValueError):
                play.environment(Path("trial"), "tester", True, game=True, textures="parallel")

    def test_stage_store_is_explicit_private_and_game_only(self):
        names = ("DXMT_LAB_STAGE_STORE", "DXMT_LAB_STAGE_STORE_PATH", "DXMT_LAB_STAGE_STORE_MB")
        with patch.dict(os.environ, {k: "reuse" for k in names}):
            for scaled in (False, True):
                base = play.environment(Path("trial"), "tester", scaled, game=True, fights="off")
                for name in names:
                    self.assertNotIn(name, base)
                self.assertEqual(play.environment(Path("trial"), "tester", scaled, game=True, stage_store="off", fights="off"), base)
                for mode in ("reuse", "verify"):
                    env = play.environment(Path("trial"), "tester", scaled, game=True, stage_store=mode, fights="off")
                    self.assertEqual(env.pop(names[0]), mode)
                    self.assertEqual(env.pop(names[1]), "trial/Home/Shaders/stages")
                    self.assertEqual(env, base)
                    with self.assertRaises(ValueError):
                        play.environment(Path("trial"), "tester", scaled, stage_store=mode)
            with self.assertRaises(ValueError):
                play.environment(Path("trial"), "tester", True, game=True, stage_store="1")

    def test_without_the_fight_settings_a_launch_is_as_before(self):
        overrides = "winemenubuilder.exe,mscoree,mshtml=d;dxgi,d3d12,winemetal=b"
        probe = dict(USER="tester", LOGNAME="tester", LANG="en_US.UTF-8", HOME="/trial/Home", CFFIXED_USER_HOME="/trial/Home",
                     TMPDIR="/trial/Home/Temp/", PATH="/trial/Wine/bin:" + play.probe.SYSTEM, XDG_CONFIG_HOME="/trial/Home/.config",
                     XDG_CACHE_HOME="/trial/Home/.cache", WINEPREFIX="/trial/Prefix", WINELOADER="/trial/Wine/bin/wine",
                     WINESERVER="/trial/Wine/bin/wineserver", WINEDEBUG="-all,err+all", WINEMSYNC="1", WINEDLLOVERRIDES=overrides,
                     DYLD_FALLBACK_LIBRARY_PATH="/trial/Wine/lib:/usr/lib", DXMT_SHADER_CACHE_PATH="/trial/Home/Shaders",
                     DXMT_LOG_PATH="C:/logs", DXMT_LOG_LEVEL="info", POE_WINE_WAITS="1", POE_WINE_SURFACE="1", POE_WINE_FILE_RESERVE="1")
        grid = dict(POE_WINE_PIXEL_GRID="76/47", DXMT_LAB_EDGE="1")
        game = dict(probe, WINEDLLOVERRIDES=overrides + ";nvapi64,nvngx,d3d11,d3d10core=d")
        scaled = dict(game, POE_WINE_TWO="1", DXMT_LAB_DISTRIBUTE="wide", DXMT_LAB_COMPUTE="1", DXMT_LAB_TILES="1", DXMT_LAB_COLOR="1",
                      DXMT_LAB_LEAD="1", DXMT_LAB_HEAP_LEAD="1", DXMT_LAB_TEXTURE_LEAD="1", DXMT_LAB_BUFFER_GROUPS="1",
                      DXMT_LAB_PIXEL_LOOPS="1", DXMT_LAB_QUAD_EXIT="1", **grid)
        make = lambda *a, **kw: list(play.environment(Path("/trial"), "tester", *a, **kw).items())
        self.assertEqual(make(True, game=True, fights="off"), list(scaled.items()))
        for fights in play.FIGHTS:  # A Retina launch, the probes and the preparation never get the settings.
            self.assertEqual(make(False, game=True, fights=fights), list(game.items()))
            self.assertEqual(make(False, fights=fights), list(probe.items()))
            self.assertEqual(make(True, fights=fights), list(dict(probe, **grid).items()))
        self.assertEqual(make(False, game=True), list(game.items()))
        self.assertEqual(make(True), list(dict(probe, **grid).items()))
        for grid in (True, False):
            with self.assertRaises(ValueError):
                make(grid, game=True, fights="1")

    def test_the_fight_settings_are_those_of_the_test_session(self):
        import session
        wanted = {}
        for name in ("fights3", "steady-headroom", "fresh-pacing", "stage-store-reuse", "stage-store-lasting"):
            wanted.update(session.OPTIONS[name])
        wanted["DXMT_LAB_STAGE_STORE_PATH"] = "/trial/Home/Shaders/stages"  # The folder this launcher always used.
        make = lambda **kw: play.environment(Path("/trial"), "tester", True, game=True, **kw)
        names = {*wanted, *(k for option in session.OPTIONS.values() for k in option)} - set(session.LAUNCHER)
        with patch.dict(os.environ, dict.fromkeys(names, "abba")):  # Nothing is inherited.
            before, after = make(fights="off"), make()
        self.assertEqual({k: v for k, v in after.items() if k not in before}, wanted)
        self.assertEqual({k: after[k] for k in before}, before)
        # The settings rely on others that the session gets from its launcher.
        needed = {k: v for k, v in session.LAUNCHER.items() if k.startswith("DXMT_LAB_")}
        self.assertEqual({k: after.get(k) for k in needed}, needed)
        self.assertEqual((after["POE_WINE_TWO"], after["POE_WINE_PIXEL_GRID"]), ("1", "76/47"))

    def test_what_somebody_picked_wins_over_the_fight_settings(self):
        make = lambda **kw: play.environment(Path("/trial"), "tester", True, game=True, **kw)
        base, fresh = make(), "DXMT_LAB_FRESH_PACING"
        for timing in ("responsive", "smooth"):
            picked, plain = make(timing=timing), make(timing=timing, fights="off")
            self.assertNotIn(fresh, picked)
            self.assertEqual({k: v for k, v in picked.items() if k not in plain}, {k: v for k, v in base.items() if k not in make(fights="off") and k != fresh})
            self.assertEqual({k: picked[k] for k in plain}, plain)
        store = {k for k in base if k.startswith("DXMT_LAB_STAGE_STORE")}
        self.assertEqual(len(store), 4)
        self.assertEqual(make(stage_store="reuse"), base)
        # Verify looks at the same entries that reuse would take.
        self.assertEqual(make(stage_store="verify"), dict(base, DXMT_LAB_STAGE_STORE="verify"))
        without = {k: v for k, v in base.items() if k not in store}
        self.assertEqual(make(stage_store="off"), without)
        # Fresh translations for a comparison must not come from the store.
        self.assertEqual(make(shaders="verify"), dict(without, DXMT_LAB_STAGE_CACHE="verify"))
        self.assertEqual(make(shaders="reuse"), dict(base, DXMT_LAB_STAGE_CACHE="reuse"))

    def test_the_launch_line_takes_every_feature_without_a_path(self):
        root, path = Path("/trial"), Path("/trial/Logs/Passes-1.bin")
        for passes in (None, path):
            for store, fights in itertools.product((None, *play.STORES), play.FIGHTS):
                env = play.environment(root, "tester", True, game=True, passes=passes, stage_store=store, fights=fights)
                line = play.options(env)
                self.assertNotIn("/trial", line)
                self.assertEqual("DXMT_LAB_STAGE_STORE=" in line, store != "off" if fights == "on" else store not in (None, "off"))
                self.assertEqual(" DXMT_LAB_FRESH_PACING=1 " in line, fights == "on")
                self.assertEqual("DXMT_LAB_PASSES" in env, bool(passes))

    def test_a_distrusted_stage_store_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp, patch("builtins.print") as shown:
            root = Path(tmp)
            play.distrusted(root)
            stages = root / "Home/Shaders/stages"
            stages.mkdir(parents=True)
            (stages / ("0" * 64)).touch()
            play.distrusted(root)
            shown.assert_not_called()
            (stages / ("distrust-" + "0" * 32)).touch()
            play.distrusted(root)
            shown.assert_called_once()
            self.assertIn("Home/Shaders/stages", shown.call_args[0][0])

    def test_stable_filter_is_only_for_scaled_gameplay(self):
        name = "DXMT_LAB_STABLE"
        with patch.dict(os.environ, {name: "1"}):
            for scaled in (True, False):
                for game in (True, False):
                    base = play.environment(Path("test"), "tester", scaled, game=game)
                    self.assertNotIn(name, base)
                    if scaled and game:
                        env = play.environment(Path("test"), "tester", True, game=True, image_filter="stable")
                        self.assertEqual(env.pop(name), "1")
                        self.assertEqual(base, env)
                    else:
                        with self.assertRaises(ValueError):
                            play.environment(Path("test"), "tester", scaled, game=game, image_filter="stable")
            with self.assertRaises(ValueError):
                play.environment(Path("test"), "tester", True, game=True, image_filter="other")

    def test_source_inputs(self):
        with patch.object(play.probe, "digest", wraps=play.probe.digest) as observe:
            play.recipe()
        names = {c.args[0].name for c in observe.call_args_list}
        self.assertTrue({"present_lead.hpp", "llvm.py", "wine-grid.patch", "poe2.patch",
                         "file-reserve.patch", "lazy-dns.patch", "game-space.patch",
                         "display-readers.patch", "frame-queue.patch", "activation.patch", "query-tail.patch",
                         "read-tickets.patch", "ready-batches.patch",
                         "filter-dxil.cpp", "dxmt_draw_test.c", "pattern.h", "shaders.h",
                         "companion.c", "37-input-pacing.patch", "38-direct-present.patch",
                         "39-sampler-detail.patch", "40-shader-cache.patch", "shader_cache.hpp",
                         "41-stable-grid.patch", "42-parallel-stages.patch", "43-frame-intervals.patch",
                          "52-heap-payloads.patch", "53-record-reads.patch", "56-packed-color.patch", "57-near-zero-reads.patch",
                          "58-pass-capture.patch", "59-stage-store.patch", "stage_store.h", "90-lasting-store.patch", "converter_id.py",
                          "61-stall-causes.patch", "65-pause-owner.patch", "77-early-discard.patch",

                          "79-narrow-outputs.patch", "narrow_varyings.hpp", "84-quad-reuse.patch", "quad_corners.hpp",
                          "78-depth-first.patch", "depth_first.hpp", "82-shader-abba.patch",
                          "83-depth-count.patch", "count_pixels.hpp"} <= names)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.cx = contextlib.ExitStack()
        self.addCleanup(self.cx.close)
        self.cx.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.tmp = Path(self.cx.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.events = []
        engine = self.tmp / "builder/engine"
        self.args = SimpleNamespace(engine=engine, upstream=self.tmp/"upstream", llvm=self.tmp/"llvm",
                                    dxc=write(self.tmp/"compiler", "synthetic zip"),
                                    game=self.tmp/"owner library"/"Path of Exile 2", output=self.tmp/"proof", profile=self.tmp/"trial",
                                    grid_76=False, action="check")
        self.args.game.mkdir(parents=True)
        self.args.build = self.args.output
        for owner, name, replacement in [
            (play, "display_ok", lambda: self.events.append("display")),
            (play.receipt, "verify_host", lambda app: None),
            (play.probe, "DXC", play.probe.digest(self.args.dxc)),
            (play.probe, "command", self.command),
            (play.client, "identify", lambda path: "import"),
            (play.client, "import_client", self.import_mock),
            (subprocess, "run", self.subprocess_mock),
            (subprocess, "Popen", self.forbidden),
        ]:
            self.cx.enter_context(patch.object(owner, name, replacement))
        # Keep real recipe hashing against the reviewed public sources, while
        # exercising profile confinement inside this test's own temporary tree.
        signature = play.recipe()
        self.cx.enter_context(patch.object(play, "recipe", lambda: signature.copy()))
        self.cx.enter_context(patch.object(play, "REPO", self.tmp/"repository"))
        r = play.receipt
        for rel in (*r.RUNTIME, r.GAME_APP + "/Contents/Info.plist", r.GAME_APP + "/Contents/MacOS/wine",
                    "lib/wine/x86_64-unix/dnsapi.so", "lib/wine/x86_64-windows/dnsapi.dll"):
            write(engine / rel, "fixture " + rel)
        for dll in ("dxgi", "d3d12", "d3d11", "d3d10core"):
            write(engine / "lib/wine/x86_64-windows" / (dll + ".dll"), "original wine component")
        write(engine / r.NAME, json.dumps(r.manifest(engine, r.LAB_GRID_TREE)))

    def forbidden(self, *args, **kwargs):
        self.fail("A real process would have started")

    def subprocess_mock(self, args, **kw):
        if play.HERE / "build.py" in args:
            self.assertIn("--companion", args)
            self.assertIn("--llvm", args)
            self.assertNotIn("--release-tar", args)
            for name, p in play.outputs(self.args.output).items():
                write(p, "synthetic " + name)
        elif play.HERE / "run.py" in args:
            self.assertIn("--lab-grid", args)
            work = self.args.output / "probes"
            write(work/"draw.out", "RESULT: PASS: all 5133232 pixels match exactly on DXMT\n"
                  "guard bytes changed 0\nLABGPU 1 execute 1 0 1 0 1 2 0\n"
                  "LABGPU 2 signal 0 0 0 0 3 4 0\nLABEND 2 2\n")
            write(work/"companion.out", "PASS companion device=10.0\n")
            write(work/"dxil.out", dxil_log())
            results = {k:play.probe.evaluate(k, work/(k+".out"), play.report) for k in play.CASES}
            hashes = play.digests(play.outputs(self.args.output))
            self.assertEqual(hashes["winemetal.so"], args[args.index("--bridge-sha256")+1])
            tree = json.loads((self.args.engine / play.receipt.NAME).read_bytes())["tree"]
            write(work/"results.json", json.dumps(dict(tree=tree, sha256=hashes,
                                                        dxc=play.probe.DXC, results=results)))
        elif args[0] == str(self.args.profile / "Wine/bin/wineserver"):
            self.assertEqual(args[1:], ["-w"])
        elif args[0] == str(self.args.profile / "Wine/bin/wine"):
            self.assertEqual(args[1:], [r"C:\Games\Path of Exile 2\PathOfExile.exe"])
            env = kw["env"]
            self.assertEqual(env["WINEPREFIX"], str(self.args.profile / "Prefix"))
            self.delivery(env, game=True)
            self.assertEqual(kw["cwd"], self.args.profile / "Prefix/drive_c" / play.client.GAME)
            self.assertFalse(any(k.startswith(("CX_", "D3DM_")) for k in env))
            self.assertNotIn("DYLD_INSERT_LIBRARIES", env)
            self.assertEqual(env.get("POE_WINE_PIXEL_GRID"), "76/47" if self.args.grid_76 else None)
            self.assertEqual(env.get("DXMT_LAB_EDGE"), "1" if self.args.grid_76 else None)
            self.events.append("play")
        else:
            self.forbidden()
        return SimpleNamespace(returncode=0)

    def delivery(self, env, game=False):
        overrides = "winemenubuilder.exe,mscoree,mshtml=d;dxgi,d3d12,winemetal=b"
        if game:
            overrides += ";nvapi64,nvngx,d3d11,d3d10core=d"
        self.assertEqual(env["WINEDLLOVERRIDES"], overrides)
        self.assertEqual(env.get("POE_WINE_READY_BATCHES"),
                         "1" if game and getattr(self.args, "ready_batches", False) else None)
        self.assertEqual(env.get("POE_WINE_READ_TICKETS"),
                         "1" if game and getattr(self.args, "read_tickets", False) else None)
        self.assertEqual(env.get("CA_DISABLE_PRESENT_ON_FINISH"),
                         "1" if game and getattr(self.args, "early_handoff", False) else None)
        grid_game = game and self.args.grid_76
        self.assertEqual(env.get("POE_WINE_TWO"), "1" if grid_game else None)
        self.assertEqual(env.get("DXMT_LAB_DISTRIBUTE"), "wide" if grid_game else None)
        for name in ("COMPUTE", "TILES", "COLOR", "LEAD", "HEAP_LEAD", "TEXTURE_LEAD",
                     "BUFFER_GROUPS", "PIXEL_LOOPS", "QUAD_EXIT"):
            self.assertEqual(env.get("DXMT_LAB_" + name), "1" if grid_game else None)
        fighting = grid_game and getattr(self.args, "fights", "on") == "on"
        for name in play.FIGHT_SETTINGS:
            self.assertEqual(env.get("DXMT_LAB_" + name), "1" if fighting else None)
        self.assertEqual(env.get("DXMT_LAB_STAGE_STORE"), "reuse" if fighting else None)
        self.assertNotIn("DXMT_LAB_INPUT_PACING", env)
        for key, rel in (("WINELOADER", "Wine/bin/wine"), ("WINESERVER", "Wine/bin/wineserver"),
                         ("HOME", "Home"), ("CFFIXED_USER_HOME", "Home"), ("TMPDIR", "Home/Temp"),
                         ("XDG_CONFIG_HOME", "Home/.config"), ("XDG_CACHE_HOME", "Home/.cache")):
            self.assertEqual(Path(env[key]), self.args.profile / rel)

    def command(self, args, cwd, env, log, timeout):
        if args[0] == "/bin/cp":
            shutil.copytree(args[-2], args[-1])
        elif "-ISB" in args:
            self.assertIn("lab_grid=True", args[3])
        elif args[1] == "wineboot.exe":
            self.delivery(env)
            write(cwd.parent / "system.reg", "fixture")
            dlls = self.args.profile / "Wine/lib/wine/x86_64-windows"
            for k in play.probe.DLLS:
                write(cwd / "windows/system32" / (k+".dll"), (dlls/(k+".dll")).read_text())
            self.assertEqual((dlls/"d3d11.dll").read_text(), "original wine component")
            self.events.append("boot")
        else:
            self.assertEqual(args[1], "reg.exe")
            self.assertIn("RetinaMode", args)

    def import_mock(self, source, drive):
        self.assertEqual(source, self.args.game)
        (drive / play.client.GAME).mkdir(parents=True)
        self.events.append("import")

    def assemble(self):
        play.build(self.args)
        self.args.source_sha256 = play.probe.digest(self.args.output / play.STAMP)

    def test_first_grid_keeps_its_own_probes_and_profile(self):
        r = play.receipt
        manifest = r.grid_manifest(self.args.engine, r.BASE_GRID_TREE)
        write(self.args.engine / r.NAME, json.dumps(manifest))
        self.assemble()
        with self.assertRaises(ValueError):
            play.check_results(self.args.output / "probes", play.digests(play.outputs(self.args.output)),
                               r.LAB_GRID_TREE)
        play.prepare(self.args, ACCOUNT)
        self.assertEqual(json.loads((self.args.profile / play.STAMP).read_bytes())["wine"], manifest)
        self.assertIn("import", self.events)

        self.args.action = "check"
        self.args.read_tickets = True
        with self.assertRaisesRegex(ValueError, "new grid Wine"):
            play.launch(self.args, ACCOUNT)

    def test_previous_ticket_build_still_runs_without_batches(self):
        r = play.receipt
        write(self.args.engine / r.NAME, json.dumps(r.grid_manifest(self.args.engine, r.TICKET_GRID_TREE)))
        self.assemble()
        play.prepare(self.args, ACCOUNT)
        self.args.action = "check"
        self.args.read_tickets = True
        play.launch(self.args, ACCOUNT)
        self.args.ready_batches = True
        with self.assertRaisesRegex(ValueError, "Completion batches require"):
            play.launch(self.args, ACCOUNT)
        self.assertNotIn("play", self.events)

    def test_opt_in_tickets_reach_only_the_client(self):
        self.assemble()
        self.args.read_tickets = True
        self.args.ready_batches = True
        self.args.early_handoff = True
        self.args.grid_76 = False
        play.prepare(self.args, ACCOUNT)
        self.args.action = "play"
        play.launch(self.args, ACCOUNT)
        self.assertIn("play", self.events)

    def test_pass_capture_lasts_for_one_launch(self):
        self.assemble()
        play.prepare(self.args, ACCOUNT)
        seen = []

        def environment(*args, **kw):
            seen.append(kw["passes"])
            return original(*args, **kw)
        original, out = play.environment, io.StringIO()
        with patch.object(play, "environment", environment), contextlib.redirect_stdout(out):
            self.args.passes = True
            play.launch(self.args, ACCOUNT)
            self.assertIn("Pass capture on. No launch.", out.getvalue())
            self.assertNotIn("play", self.events)
            self.args.action = "play"
            play.launch(self.args, ACCOUNT)
            self.args.passes = False
            play.launch(self.args, ACCOUNT)
        log = (self.args.profile / "Logs/Game.log").read_text()
        run = re.findall(r"^LABRUN (\S+) (.*)$", log, re.M)
        self.assertEqual([name for name, _ in run], [seen[1].name])  # Neither the check nor the plain launch.
        self.assertTrue(run[0][1].startswith(f"driver={self.args.source_sha256[:12]} "))
        self.assertIn("Recorded with " + run[0][1] + "\n", out.getvalue())
        self.assertNotIn(str(self.args.profile), run[0][1])
        self.assertEqual(self.events.count("play"), 2)
        self.assertIn("was not written", out.getvalue())
        for path in seen[:2]:
            self.assertEqual(path.parent, self.args.profile / "Logs")
            self.assertRegex(path.name, r"^Passes-\d{8}-\d{6}\.bin$")
            self.assertFalse(path.exists())
        self.assertIsNone(seen[2])
        self.args.passes = True
        idle, out = play.wait_idle, io.StringIO()

        def wait(root, env, timeout):
            if timeout is None:  # The patcher and the game have both closed.
                for end in ("", ".1"):
                    Path(str(seen[-1]) + end).write_bytes(b"x")
            return idle(root, env, timeout)
        with patch.object(play, "environment", environment), patch.object(play, "wait_idle", wait), \
                patch.object(play.time, "strftime", return_value="Passes-2.bin"), contextlib.redirect_stdout(out):
            play.launch(self.args, ACCOUNT)
        self.assertEqual([s.rsplit("/", 1)[-1] for s in out.getvalue().splitlines() if s.startswith("Pass capture /")],
                         ["Passes-2.bin", "Passes-2.bin.1"])
        with patch.object(play.shutil, "disk_usage", return_value=SimpleNamespace(free=1 << 30)):
            with self.assertRaisesRegex(ValueError, "4 GiB"):
                play.launch(self.args, ACCOUNT)
        with patch.object(play.time, "strftime", return_value="Passes-1.bin"):
            write(self.args.profile / "Logs/Passes-1.bin", "older capture")
            with self.assertRaisesRegex(ValueError, "Wait"):
                play.launch(self.args, ACCOUNT)
        self.assertEqual(self.events.count("play"), 3)

    def test_clean_and_grid(self):
        self.assemble()
        for flag in (True,False):
            self.args.grid_76 = flag
            self.args.profile = self.tmp / ("trial profile " + str(flag))
            self.events.clear()
            play.prepare(self.args, ACCOUNT)
            seed = (self.args.profile / "Home" / play.client.CONFIG).read_text(encoding="utf-8-sig")
            self.assertIn("renderer_type=DirectX12", seed)
            self.assertIn("vsync_mode=" + ("Off" if flag else "Locked"), seed)
            self.assertEqual("screenspace_effects_resolution=0" in seed, flag)
            self.assertIn("resolution_width=" + ("2432" if flag else "2560"), seed)
            self.args.action = "check"
            for fights in ("off", "on"):
                self.args.fights = fights
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    play.launch(self.args, ACCOUNT)
                self.assertIn(f"Fight settings {fights}. " if flag else "Fight settings off, they need grid 76. ", out.getvalue())
                self.assertIn(f"Stage store {'reuse' if flag and fights == 'on' else 'off'}. ", out.getvalue())
            self.assertNotIn("play", self.events)
            self.args.action = "play"
            with patch.dict(os.environ, {"CX_ACTIVE_GRAPHICS_BACKEND":"foreign",
                                        "DYLD_INSERT_LIBRARIES":"foreign"}):
                play.launch(self.args, ACCOUNT)
            self.assertEqual(self.events.count("display"), 4 if flag else 0)
            self.assertEqual([s for s in self.events if s!="display"], ["boot", "import", "play"])
            with self.assertRaises(ValueError):
                play.prepare(self.args, ACCOUNT)

    def test_a_launch_without_the_fight_settings(self):
        self.assemble()
        self.args.grid_76 = True
        play.prepare(self.args, ACCOUNT)
        self.args.action, self.args.fights = "play", "off"
        play.launch(self.args, ACCOUNT)
        self.assertIn("play", self.events)

    def test_the_command_line_leaves_the_choice_open(self):
        seen = []
        base = ["play.py", "play", "--profile", "/trial", "--source-sha256", "a" * 64]
        with patch.object(play, "bind"), patch.object(play, "wine", SimpleNamespace(check_host=lambda: None), create=True), \
                patch.object(play, "launch", lambda args, account: seen.append((args.fights, args.stage_store))):
            for extra in ([], ["--fights", "off"], ["--stage-store", "verify"], ["--stage-store", "off"]):
                with patch.object(sys, "argv", base + extra):
                    play.main()
            with patch.object(sys, "argv", base + ["--fights", "1"]), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                play.main()
        self.assertEqual(seen, [("on", None), ("off", None), ("on", "verify"), ("on", "off")])

    def test_fake_probe_or_wrong_digest(self):
        self.assemble()
        path = self.args.output / play.STAMP
        self.args.source_sha256 = "a"*64
        with self.assertRaises(ValueError):
            play.prepare(self.args, ACCOUNT)
        path.write_bytes((self.args.output/"probes/results.json").read_bytes())
        self.args.source_sha256 = play.probe.digest(path)
        with self.assertRaises(ValueError):
            play.prepare(self.args, ACCOUNT)
        self.assertFalse(self.args.profile.exists())

    def test_missing_proof(self):
        self.assemble()
        work = self.args.output/"probes"
        write(work/"companion.out", "FAIL\n")
        with self.assertRaises(ValueError):
            play.check_results(work, play.digests(play.outputs(self.args.output)), play.receipt.LAB_GRID_TREE)

    def test_mixed_modules_and_prefix(self):
        self.assemble()
        for path in play.outputs(self.args.output).values():
            before=path.read_bytes()
            path.write_text("other build")
            with self.assertRaises(ValueError):
                play.prepare(self.args, ACCOUNT)
            path.write_bytes(before)
        play.prepare(self.args, ACCOUNT)
        self.args.action = "play"
        for component in ("Wine/lib/wine/x86_64-unix/winemetal.so", "Wine/bin/wine",
                          "Prefix/drive_c/windows/system32/dxgi.dll", "Prefix/drive_c/windows/system32/d3d12.dll"):
            path = self.args.profile / component
            before=path.read_bytes()
            path.write_text("modified")
            with self.assertRaises(ValueError):
                play.launch(self.args, ACCOUNT)
            path.write_bytes(before)
        (self.args.profile/"Prefix/dosdevices/z:").unlink()
        (self.args.profile/"Prefix/dosdevices/z:").symlink_to(self.tmp)
        with self.assertRaises(ValueError):
            play.launch(self.args, ACCOUNT)
        self.assertNotIn("play", self.events)

    def test_separation(self):
        r,engine = play.receipt,self.args.engine
        with self.assertRaises(SystemExit):
            r.verify_build(engine)
        with self.assertRaises(SystemExit):
            r.verify_build(engine, installed=True)
        with self.assertRaises(SystemExit):
            r.verify_build(engine, installed=True, lab_grid=True)
        write(engine / r.NAME, json.dumps(r.manifest(engine,r.POE_TREE)))
        with self.assertRaises(SystemExit):
            play.clean_engine(engine)
        for p in ("i386-windows/ntdll.dll","i386-windows/dnsapi.dll","x86_64-windows/wow64cpu.dll"):
            write(engine/"lib/wine"/p, "32")
        write(engine / r.NAME, json.dumps(r.manifest(engine,r.LAB_GRID_TREE)))
        with self.assertRaises(ValueError):
            play.clean_engine(engine)

    def test_reference_bridge(self):
        with patch.object(play.probe, "BRIDGE", play.hashlib.sha256(b"synthetic winemetal.so").hexdigest()):
            with self.assertRaises(ValueError):
                self.assemble()
        self.assertFalse((self.args.output/play.STAMP).exists())

    def test_blocked_display(self):
        self.assemble()
        self.args.grid_76 = True
        with patch.object(play, "display_ok", side_effect=ValueError("unmatched")):
            with self.assertRaises(ValueError):
                play.prepare(self.args, ACCOUNT)
        self.assertFalse(self.args.profile.exists())

    def test_missing_profile_does_not_create_files(self):
        self.args.profile.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            play.launch(self.args, ACCOUNT)
        self.assertEqual(list(self.args.profile.iterdir()), [])

    def test_abort_no_link(self):
        self.assemble()
        with patch.object(play.client,"import_client",side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                play.prepare(self.args, ACCOUNT)
        self.assertFalse((self.args.profile / play.STAMP).exists())
        self.args.action="play"
        with self.assertRaises(ValueError):
            play.launch(self.args,ACCOUNT)
        self.assertNotIn("play",self.events)


if __name__ == "__main__":
    REPOSITORY = Path(sys.argv.pop(1)).resolve(strict=True) if len(sys.argv)>1 else HERE.parents[1]
    play.bind(REPOSITORY)
    unittest.main(verbosity=2)
