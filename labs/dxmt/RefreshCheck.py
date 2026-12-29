"""Run with python3 -IB RefreshCheck.py. No Wine, Finder, profile or subprocess access."""
import contextlib
from importlib.machinery import SourceFileLoader
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desk as d
import run as probe
from test_upgrade import Cut, Fixture, PATHS, WINE, put

# Use Desk's real adjacent-file loader. Keep engine and client binding inert.
execute = SourceFileLoader.exec_module
def local(loader, module):
    execute(loader, module)
    if module.__name__ == "renderer_play":
        module.bind = lambda repo: None

with patch.object(SourceFileLoader, "exec_module", local):
    c = d.controller()
u, p = c.upgrade, c.play
p.probe = probe
p.receipt = SimpleNamespace(VERSION=WINE["wine"], LAB_GRID_TREES=(WINE["tree"],))
OLD = dict(format="local-dxmt-2", dxmt="f9bff574266e135291e00099de2268738b1f72ce",
           directx="9df86f2341616ef1888ae59919feaa6d4fad693d",
           inputs="e2b5f4a663627c2877bfac33ce0a4c9fd91dbada8492a3cb4b06f71c9f20d258")
NEW = dict(OLD, inputs=u.sha(b"reviewed future recipe"))


class Listed(unittest.TestCase):
    def test_this_version_is_listed_for_the_next_one(self):
        # A fresh interpreter, because this file replaces parts of the recipe.
        code = "import sys; sys.path.insert(0, sys.argv[1]); import desk; print(desk.key())"
        key = subprocess.run([sys.executable, "-IB", "-c", code, str(HERE)], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        self.assertEqual(c.PREDECESSORS[0], key, f'Add as the first line of PREDECESSORS in controller.py: "{key}",')


class Refresh(unittest.TestCase):
    def setUp(self):
        ctx = contextlib.ExitStack()
        self.addCleanup(ctx.close)
        enter = ctx.enter_context
        enter(contextlib.redirect_stdout(io.StringIO()))
        enter(patch.object(subprocess, "Popen", side_effect=AssertionError("external process")))
        lab = Path(enter(tempfile.TemporaryDirectory(dir=HERE, prefix="mock lab ")))
        self.f = Fixture(lab)
        self.folder = self.f.desk
        trial = self.folder / "trial-existing"
        trial.mkdir(mode=0o700)
        self.root = self.f.root.rename(trial / "session")
        self.build = self.f.builds["A"][0].rename(trial / "driver-build")
        shutil.rmtree(self.f.builds["B"][0])  # no other donor package
        self.inputs = lab / "DXMTInputs"
        self.inputs.mkdir(mode=0o700)
        self.current, self.next, self.jobs, self.calls = NEW, "B", [], []
        self.initial = self.package(self.build, "A", OLD)
        put(self.root / u.STAMP, (self.build / u.STAMP).read_bytes())
        self.old_slot = self.folder / (c.LEGACY + ".json")
        d.save(self.old_slot, [d.entry(str(self.root), self.initial)])
        protected = ("Home/state","Prefix/drive_c/users/mock/state","Prefix/system.reg",
                     "Prefix/drive_c/windows/system32/d3d11.dll","Prefix/drive_c/client/marker","display")
        self.preserved = [put(self.root / n, n.encode()) for n in protected] + [self.root / "session.lock"]
        self.before = self.snapshot()
        self.addCleanup(self.private_cleanup, lab)
        enter(patch.object(p, "recipe", side_effect=lambda:self.current))
        enter(patch.object(d, "controller", return_value=c))
        enter(patch.object(d, "key", side_effect=c.recipe_key))
        enter(patch.object(c, "attest_idle", return_value=(WINE, True)))
        enter(patch.object(d, "call", side_effect=self.call))
        for api, name in ((d,"make"),(p,"prepare"),(p,"launch"),(p,"profile_files")):
            enter(patch.object(api, name, side_effect=AssertionError(name)))

    @staticmethod
    def private_cleanup(lab):
        for directory, _, _ in os.walk(lab):
            os.chmod(directory, 0o700)

    def snapshot(self):
        return [(f.stat().st_ino, f.read_bytes()) for f in self.preserved]

    def package(self, folder, tag, recipe):
        hashes = {}
        for name, path in p.outputs(folder).items():
            data = (tag + "-" + name).encode()
            put(path, data)
            hashes[name] = u.sha(data)
        raw = p.encode(dict(recipe, wine=WINE, sha256=hashes, dxc=probe.DXC, cases=list(p.CASES)))
        put(folder / u.STAMP, raw)
        return u.sha(raw)

    def call(self, action, *args):
        self.calls.append(action)
        opts = dict(zip(args[::2], args[1::2]))
        if action == "build":
            self.assertEqual(set(opts), {"--engine","--upstream","--dxc","--llvm","--output"})
            self.assertTrue(all(self.inputs in Path(v).parents for k,v in opts.items() if k!="--output"))
            job = opts["--output"]
            self.assertEqual(job.parent.parent, self.folder)
            self.assertTrue(job.parent.name.startswith("refresh-"))
            self.jobs.append(job)
            return self.package(job, self.next, self.current)
        self.assertIn(action, ("check","play"))  # prepare must never be called
        self.assertEqual(opts["--profile"], self.root)
        p.verify_stamp(self.root / u.STAMP, opts["--source-sha256"])

    def menu(self, letter):
        with patch("builtins.input", side_effect=[letter]), patch.object(d,"pick",return_value=self.inputs) as pick, \
             patch.object(d,"preflight") as preflight:
            args = d.menu()
        if letter == "r":
            self.assertEqual(pick.call_count, 1)
            self.assertIn("DXMTInputs", pick.call_args[0][0])
            preflight.assert_called_once_with(self.inputs)
        else:
            pick.assert_not_called()
        d.perform(self.folder, args)

    def check(self, tag):
        for rel, name in PATHS:
            self.assertEqual((self.root / rel / name).read_bytes(), (tag+"-"+name).encode())
        self.assertFalse((self.folder / d.PENDING).exists())
        record = u.parse(self.f.record.read_bytes())
        digest = u.sha((self.root / u.STAMP).read_bytes())
        self.assertIsNone(record["pending"])
        self.assertEqual(record["active"]["digest"], digest)
        self.assertEqual(record["original"]["digest"], self.initial)
        if record["previous"] is not None:
            self.assertEqual(d.choice(self.folder, d.CURRENT), d.entry(str(self.root), digest))
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(list(self.folder.glob("trial-*")), [self.root.parent])
        self.assertFalse(any(path.parent.exists() for path in self.jobs))

    def interrupt(self, phase):
        replace = u.replace
        def after(*args):
            replace(*args)
            name, data = args[2:4]
            if name == u.STAMP and phase == ("inhibit" if data==u.INHIBIT else "receipt"):
                raise Cut
            if name == self.f.record.name and phase == "commit":
                record = u.parse(data)
                if record["pending"] and record["active"]["digest"] != self.initial:
                    raise Cut
        with patch.object(u, "replace", after), self.assertRaises(Cut):
            self.menu("r")
        self.assertEqual(d.choice(self.folder, d.PENDING)["profile"], str(self.root))
        with self.assertRaisesRegex(ValueError, "Recover"):
            self.menu("s")

    def test_finder_reuses_single_session_after_removing_builds(self):
        self.menu("r")
        self.assertEqual(self.calls, ["build"])
        shutil.rmtree(self.build)
        self.check("B")
        self.menu("s")
        self.menu("v")
        self.check("A")
        with self.assertRaisesRegex(ValueError, "another source version"):
            self.menu("s")
        self.current = OLD
        self.menu("s")
        self.assertEqual(self.calls, ["build","play","play"])

    def test_refresh_buffer_views_then_restore(self):
        self.refresh_previous("452256355e665c926a84d2a9f7b0b0e79496528f553edbe95faf36cf2e1883e2")

    def test_refresh_texture_views_then_restore(self):
        self.refresh_previous("907cc8b81e681a8b50de792fc341e66aaa6ccec55117f731b19973dc951e25a0")

    def test_refresh_bindings_then_restore(self):
        self.refresh_previous("f3a0555aa798edd9fd6f02ca977d671db87862fd39f817eb0be0d893821beed0")

    def test_refresh_0230_then_restore(self):
        self.refresh_previous("26744fa2a89b585bd933f8c69b509777f4a6bea6d851da2b1b1c809179581ec7")

    def test_refresh_attachments_then_restore(self):
        self.refresh_previous("e91f677e5850152b4c57bccacadeebcfdaaf12032b3842a250c76bd27d671600")

    def test_refresh_layouts_then_restore(self):
        self.refresh_previous("adf70f8a51fe9de3a3962f7de2881ecd723797eec014aba95cde68f52a1576a2")

    def test_refresh_depth_then_restore(self):
        self.refresh_previous("9306b9f49bf66656199cff17547a8c70270f40bab80529e1323f4e888b69824f")

    def test_refresh_allocators_then_restore(self):
        self.refresh_previous("ad0db3c68280b125f3027003f0dc48929e61910e74ab7e0e08cbca96cb5135b7")

    def test_refresh_0220_then_restore(self):
        self.refresh_previous("2f1db538b178822a3332f2bd9beabfde424810c3fedeba111b0882c9e06e6491")

    def test_refresh_019_before_older_slots_and_restore(self):
        self.refresh_previous("3071c819da8dda00262311b94cfa08b8d7d60cc9dda398fb8e4c9af589dd5621")

    def test_refresh_0194_before_older_slots_and_restore(self):
        self.refresh_previous("b724c41cf68da2a90b3cd0bef594b0abf858990e5ae166ae0e0da878b9c5e01a")

    def test_refresh_0200_before_older_slots_and_restore(self):
        self.refresh_previous("016aeb5e326c18426de10c09afe1186e161fc1cbd6f716b67c643852dd4082b7")

    def test_refresh_0195_before_older_slots_and_restore(self):
        self.refresh_previous("75457afe74d0eb6cc6dfda9a90c3a09a879fc5b91a15aa2a0b7b948585a83689")

    def test_refresh_offsets_then_restore(self):
        self.refresh_previous("145f7ca495967653ced606996ad930e66cfef482c1d000d1694ddc734ac9b3c3")

    def test_refresh_024_then_restore(self):
        self.refresh_previous("4eb1f56f129e3a06a1eac18735014813686f4c007f0647b20713ef992e7a5d64")

    def test_refresh_before_pass_capture_then_restore(self):
        self.refresh_previous("917029294b4dc51dfce3595f0818bafa45e75e7c942c747da258b84a8d3b386f")

    def test_refresh_after_fight_settings_then_restore(self):
        self.refresh_previous("e77a5671b59255e4c4dda395455b31d24fff5e6b0c94cdb8ea935390e9dad455")

    def test_refresh_before_fight_settings_then_restore(self):
        self.refresh_previous("9e521ba645577a82272e3001c385bdef12fb3031a374bd9515cf296bd4b8fd47")

    def refresh_previous(self, inputs):
        previous = dict(OLD, inputs=inputs)
        key = u.sha(p.encode(previous))
        self.assertIn(key, c.PREDECESSORS)
        self.initial = self.package(self.build, "A", previous)
        put(self.root / u.STAMP, (self.build / u.STAMP).read_bytes())
        # An older slot also exists. Refresh must select the recent profile.
        d.save(self.old_slot, [d.entry(str(self.folder / "other-profile"), "a"*64)])
        slot = self.folder / (key + ".json")
        d.save(slot, [d.entry(str(self.root), self.initial)])
        self.menu("r")
        self.check("B")
        self.menu("v")
        self.check("A")
        self.current = previous
        self.menu("s")
        self.assertEqual(self.calls, ["build", "play"])

    def test_second_update_then_original(self):
        self.menu("r")
        shutil.rmtree(self.build)
        self.next = "C"
        self.menu("r")
        self.check("C")
        self.menu("o")
        self.check("A")

    def test_recovery_across_commit_without_external_builds(self):
        self.interrupt("commit")
        shutil.rmtree(self.build)
        self.menu("x")
        self.check("B")

    def test_recovery_prior_to_commit(self):
        self.interrupt("inhibit")
        shutil.rmtree(self.build)
        self.menu("x")
        self.check("A")

    def test_final_receipt_never_reinhibited(self):
        self.interrupt("receipt")
        replace = u.replace
        def guarded(*args):
            self.assertNotEqual(args[2], u.STAMP)
            return replace(*args)
        with patch.object(u,"replace",guarded):
            self.menu("x")
        self.check("B")

    def test_disk_budget_before_inhibition(self):
        with patch.object(os,"fstatvfs", return_value=SimpleNamespace(f_bavail=0,f_frsize=4096)), \
             self.assertRaisesRegex(ValueError,"Free disk"):
            self.menu("r")
        self.check("A")

    def test_interrupted_copy_then_recovery_requires_space(self):
        replace = u.replace
        def full(*args):
            if args[2] == "dxgi.dll" or (args[2] == u.SO and args[3].startswith(b"A-")):
                raise OSError("virtual volume full")
            return replace(*args)
        with patch.object(u, "replace", full):
            for key in ("r","x"):
                with self.assertRaisesRegex(OSError, "virtual volume full"):
                    self.menu(key)
                self.assertEqual((self.root / u.STAMP).read_bytes(), u.INHIBIT)
                self.assertTrue(d.choice(self.folder,d.PENDING))
        self.menu("x")
        self.check("A")

    def receipt_drift(self, point):
        save, replace = c.desk.save, u.replace
        stamp = self.root / u.STAMP
        def on_selection(path, items):
            save(path, items)
            if point == path.name:
                put(stamp, b"unrecognized")
        def on_journal(*args):
            replace(*args)
            if point == "journal" and args[2] == self.f.record.name and u.parse(args[3])["pending"]:
                put(stamp, b"unrecognized")
        with patch.object(c.desk,"save",on_selection), patch.object(u,"replace",on_journal), \
             self.assertRaises(ValueError):
            self.menu("r")
        self.assertEqual(stamp.read_bytes(), b"unrecognized")
        put(stamp, u.INHIBIT if point == d.CURRENT else (self.build / u.STAMP).read_bytes())
        self.menu("x")
        self.check("B" if point == d.CURRENT else "A")

    def test_external_receipt_change_preserved(self):
        self.receipt_drift(d.PENDING)

    def test_receipt_drift_after_journal(self):
        self.receipt_drift("journal")

    def test_receipt_drift_during_publication(self):
        self.receipt_drift(d.CURRENT)

    def test_interrupted_recovery_with_paths_or_authorization_missing(self):
        self.interrupt("inhibit")
        with self.assertRaisesRegex(ValueError,"Recover"):
            d.perform(self.folder, SimpleNamespace(action="use"))
        parked = self.root.rename(self.root.with_name("moved-session"))
        with self.assertRaises((ValueError, OSError)):
            self.menu("x")
        parked.rename(self.root)
        proof = self.old_slot.rename(self.folder / "parked-approval")
        with self.assertRaisesRegex(ValueError, "approval"):
            self.menu("x")
        proof.rename(self.old_slot)
        self.menu("x")
        self.check("A")

    def test_publication_folder_drift(self):
        system = self.root / PATHS[-1][0]
        parked = system.with_name("parked")
        save = c.desk.save
        def move(path, items):
            save(path, items)
            if path.name == d.CURRENT:
                system.rename(parked)
                system.mkdir(mode=0o700)
        with patch.object(c.desk,"save",move), self.assertRaisesRegex(ValueError,"Managed folder changed"):
            self.menu("r")
        self.assertEqual((self.root / u.STAMP).read_bytes(), u.INHIBIT)
        system.rmdir()
        parked.rename(system)
        self.menu("x")
        self.check("B")

    def test_cli_bad_target_approval(self):
        package = self.f.builds["B"][0]
        package.mkdir(mode=0o700)
        digest = self.package(package,"B",NEW)
        def action(act, build, proof):
            args=c.parse([act,"--profile",str(self.root),"--build",str(build),"--source-sha256",proof])
            c.dispatch(self.folder, args)
        action("register", self.build, self.initial)
        put(self.folder / (d.key()+".json"), b"malformed")
        with self.assertRaises(ValueError):
            action("update", package, digest)
        self.check("A")

    def test_recover_same_recipe_under_new_checkout(self):
        self.current = OLD
        self.interrupt("commit")
        self.current = NEW
        pending = d.choice(self.folder, d.PENDING)
        d.save(self.folder / d.PENDING, [dict(pending, sha256=self.initial)])
        with self.assertRaisesRegex(ValueError, "approval"):
            self.menu("x")
        self.assertEqual((self.root / u.STAMP).read_bytes(), u.INHIBIT)
        d.save(self.folder / d.PENDING, [pending])
        self.menu("x")
        self.check("B")

    def test_original_after_rebuild_then_recipe_change(self):
        self.current = OLD
        self.menu("r")
        self.check("B")
        self.current, self.next = NEW, "C"
        self.menu("r")
        self.check("C")
        approval = d.read(self.old_slot)
        d.save(self.old_slot, [dict(approval[0], profile=str(self.folder / "other-session"))])
        with self.assertRaisesRegex(ValueError, "approval"):
            self.menu("o")
        self.check("C")
        d.save(self.old_slot, approval)
        self.menu("o")
        self.check("A")


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main(verbosity=2)
