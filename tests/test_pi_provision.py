"""Runs the Pi Zero install.sh and provision.sh for real, against a scratch root.

Commands that would touch the host (apt-get, systemctl, chown...) are stubs on
PATH that log their arguments. `ssh` is a stub that runs the remote command
locally, so provision.sh drives the real install.sh end to end. Not covered:
actual hardware, the real apt archive, and a real reboot.
"""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

PI_ZERO = Path(__file__).resolve().parents[1] / "apps" / "pi-zero-client"
ADDRESS = "https://bucket.example.com/m/not-a-real-secret/manifest.json"
CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=abc-02 rootwait quiet\n"
CONFIG = "dtoverlay=vc4-kms-v3d\n"

LOGGED = ("apt-get", "systemd-run", "usermod", "chown")
SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$STUB_LOG"
[ "$1" = is-active ] || exit 0
shift
# Like systemctl, succeed if ANY requested unit is active.
for unit in "$@"; do
  [ "$unit" = --quiet ] || [ "$unit" = "$INACTIVE_UNIT" ] || exit 0
done
exit 3
"""

SSH = """#!/bin/bash
# Drop client options and the host, then run the remote command here.
while [ $# -gt 0 ]; do
  case "$1" in -o) shift 2 ;; -t) shift ;; *) break ;; esac
done
shift
echo "ssh $*" >> "$STUB_LOG"
# A reboot is simulated by install.sh having asked for one.
if [ "$*" = "cat /proc/sys/kernel/random/boot_id" ]; then
  grep -q '^systemd-run .*reboot' "$STUB_LOG" && echo after || echo before
  exit 0
fi
# Run the actual post-boot checks against the scratch filesystem.
cmd="$*"
app=/opt/frame
exec bash -c "${cmd//$app/$FRAME_INSTALL_ROOT$app}"
"""


class PiProvisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root = base / "root"
        self.boot = self.root / "boot" / "firmware"
        self.app = self.root / "opt" / "frame"
        self.units = self.root / "etc" / "systemd" / "system"
        self.boot.mkdir(parents=True)
        self.units.mkdir(parents=True)
        (self.boot / "cmdline.txt").write_text(CMDLINE)
        (self.boot / "config.txt").write_text(CONFIG)
        self.set_os("bookworm")
        self.address = base / "address.txt"
        self.address.write_text(ADDRESS + "\n")
        self.log = base / "log"
        self.log.touch()

        bin_dir = base / "bin"
        bin_dir.mkdir()
        for name in LOGGED:
            self.stub(bin_dir / name, f'#!/bin/bash\necho "{name} $*" >> "$STUB_LOG"\n')
        self.stub(bin_dir / "id", '#!/bin/bash\n[ "$1" = -un ] && echo tcd || echo 0\n')
        self.stub(bin_dir / "sudo", '#!/bin/bash\nexec "$@"\n')
        self.stub(bin_dir / "sync", "#!/bin/bash\n")
        self.stub(bin_dir / "ssh", SSH)
        self.stub(bin_dir / "systemctl", SYSTEMCTL)
        self.stub(bin_dir / "journalctl", '#!/bin/bash\necho "$SYNC_LOG"\n')
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(base), "TMPDIR": str(base),
            "STUB_LOG": str(self.log), "FRAME_INSTALL_ROOT": str(self.root),
            "FRAME_PROVISION_TRIES": "2", "FRAME_PROVISION_PAUSE": "0",
            "SYNC_LOG": "Sync done: downloaded=1 skipped=0 failed=0 holes=0",
        }

    def stub(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def set_os(self, codename):
        (self.root / "etc" / "os-release").write_text(f"VERSION_CODENAME={codename}\n")

    def run_script(self, script, *args, **env):
        return subprocess.run(["bash", str(PI_ZERO / script), *map(str, args)], text=True,
                              capture_output=True, env={**self.env, **env}, timeout=60)

    def install(self, *args):
        return self.run_script("install.sh", *args)

    def provision(self, **env):
        self.log.write_text("")  # Each simulated reboot starts with a fresh log.
        (self.app / "images").mkdir(parents=True, exist_ok=True)
        (self.app / "images" / "a.jpg").write_bytes(b"photo")
        (self.app / "manifest.json").write_text('{"photos":[{"id":"a.jpg"}]}')
        return self.run_script("provision.sh", "--manifest-file", self.address, "tcd@frame.local", **env)

    def tree(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file()}

    def assert_refused(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)

    def test_fresh_install(self):
        result = self.install("--user", "kim", "--manifest-file", self.address)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("viewer.py", "frame_sync.py", "frame_cache.py"):
            self.assertEqual((self.app / name).read_bytes(), (PI_ZERO / name).read_bytes())
        env = self.app / ".env"
        self.assertEqual(env.read_text(), f"FRAME_MANIFEST_URL={ADDRESS}\n")
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        for unit in ("frame-fb.service", "frame-sync.service"):
            text = (self.units / unit).read_text()
            self.assertIn("\nUser=kim\nGroup=kim\n", text)
            self.assertNotIn("tcd", text)
        self.assertTrue((self.units / "frame-fb.service.d" / "override.conf").exists())
        log = self.log.read_text()
        self.assertIn(f"chown -R kim:kim {self.app}\n", log)
        self.assertIn("systemctl enable frame-fb.service frame-sync.service frame-sync.timer\n", log)
        self.assertIn("systemctl mask getty@tty1.service\n", log)
        self.assertNotIn("reboot", log)

    def test_every_module_the_client_imports_is_installed(self):
        self.install("--user", "tcd", "--manifest-file", self.address)
        local = {p.name for p in PI_ZERO.glob("*.py")}
        self.assertEqual({p.name for p in self.app.glob("*.py")}, local)

    def test_boot_config_keeps_existing_settings(self):
        self.install("--user", "tcd", "--manifest-file", self.address)
        self.assertEqual((self.boot / "cmdline.txt").read_text(),
                         CMDLINE.strip() + " consoleblank=0 vt.global_cursor_default=0\n")
        self.assertEqual((self.boot / "config.txt").read_text(), CONFIG)
        self.assertEqual((self.boot / "cmdline.txt.before-frame").read_text(), CMDLINE)

    def test_rerun_changes_nothing_and_keeps_photos_and_address(self):
        self.install("--user", "tcd", "--manifest-file", self.address)
        (self.app / "images" / "a.jpg").write_bytes(b"photo")
        (self.app / "manifest.json").write_text("{}")
        before = self.tree()
        result = self.install("--user", "tcd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tree(), before)

    def test_refusals_change_nothing(self):
        bad = self.address.with_name("bad")
        bad.write_text("https://x.example/a\nEVIL=secret-thing\n")
        spaced = self.address.with_name("spaced")
        spaced.write_text("https://x.example/a secret-thing")
        before = self.tree()
        user = ("--user", "tcd")
        self.assert_refused(self.install(*user), "needs --manifest-file")
        self.assert_refused(self.install("--user", "root"), "must not run as root")
        self.assert_refused(self.install("--user", "a b"), "login user")
        for path in (bad, spaced):
            result = self.install(*user, "--manifest-file", path)
            self.assert_refused(result, "one https:// address")
            self.assertNotIn("secret-thing", result.stdout + result.stderr)
        self.assertEqual(self.tree(), before)
        self.set_os("trixie")
        self.assert_refused(self.install(*user, "--manifest-file", self.address), "Legacy, 32-bit")
        self.assertEqual(self.log.read_text(), "")

    def test_invalid_boot_config_refused_before_any_changes(self):
        for line in ("console=tty1 quiet", "console=tty1 root= quiet", "nfsroot=server:/path"):
            with self.subTest(cmdline=line):
                (self.boot / "cmdline.txt").write_text(line + "\n")
                before = self.tree()
                result = self.install("--user", "tcd", "--manifest-file", self.address, "--reboot")
                self.assert_refused(result, "no root=")
                self.assertEqual(self.log.read_text(), "")
                self.assertEqual(self.tree(), before)

    def test_provision_end_to_end(self):
        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Done. The frame is showing photos", result.stdout)
        self.assertIn(ADDRESS, (self.app / ".env").read_text())
        log = self.log.read_text()
        self.assertNotIn("not-a-real-secret", log + result.stdout + result.stderr)
        upload = next(line for line in log.splitlines() if "/address'" in line)
        upload_dir = Path(upload.split("'")[1]).parent
        self.assertEqual(upload_dir.parent, Path("/tmp"))
        self.assertFalse(upload_dir.exists(), "upload directory left behind")

    def test_provision_requires_both_units(self):
        for unit in ("frame-fb.service", "frame-sync.timer"):
            with self.subTest(inactive=unit):
                self.assert_refused(self.provision(INACTIVE_UNIT=unit), "gave up waiting")

    def test_provision_requires_a_local_manifest(self):
        result = self.run_script("provision.sh", "--manifest-file", self.address, "pi")
        self.assert_refused(result, "gave up waiting")

    def test_provision_rejects_failed_updates_with_cached_manifest(self):
        for message in ("Manifest fetch failed (offline?)",
                        "Download failed for unchanged.jpg: timeout",
                        "Sync done: downloaded=1 skipped=0 failed=1 holes=0",
                        "Sync done: downloaded=0 skipped=0 failed=0 holes=1"):
            with self.subTest(message=message):
                self.assert_refused(self.provision(SYNC_LOG=message), "gave up waiting")

    def test_provision_accepts_reused_or_unchanged_photos(self):
        for message in ("Sync done: downloaded=0 skipped=1 failed=0 holes=1",
                        "Manifest unchanged; local window verified playable.",
                        "Manifest content signature unchanged.", "Manifest unchanged (304)."):
            with self.subTest(message=message):
                result = self.provision(SYNC_LOG=message)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_provision_stops_when_install_fails(self):
        self.set_os("trixie")
        result = self.run_script("provision.sh", "--manifest-file", self.address, "pi")
        self.assert_refused(result, "the install failed")
        self.assertNotIn("Waiting", result.stdout)

    def test_provision_needs_an_address(self):
        self.assert_refused(self.run_script("provision.sh", "pi"), "no manifest address")
        self.assertEqual(self.log.read_text(), "")

    def test_scripts_are_executable(self):
        for name in ("install.sh", "provision.sh"):
            self.assertTrue(os.access(PI_ZERO / name, os.X_OK), name)


if __name__ == "__main__":
    unittest.main()
