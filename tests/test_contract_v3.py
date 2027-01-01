"""Frame v3 contract: shared cases, a second implementation, and whole-show runs."""
import importlib.util
import json
from pathlib import Path
import random
import re
import shutil
import subprocess
import unittest

CONTRACT = Path(__file__).resolve().parents[1] / "contract" / "v3"
CASE_FILES = ("changes.json", "downloads.json", "formats.json", "publishing.json", "timing.json")
_spec = importlib.util.spec_from_file_location("frame_contract", CONTRACT / "frame_contract.py")
contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contract)


class SharedCases(unittest.TestCase):
    def test_python_reference(self):
        self.assertEqual(sorted(p.name for p in (CONTRACT / "cases").glob("*.json")), list(CASE_FILES))
        for name in CASE_FILES:
            for case in json.loads((CONTRACT / "cases" / name).read_text()):
                with self.subTest(file=name, case=case["name"]):
                    self.assertEqual(getattr(contract, case["call"])(**case["input"]), case["expect"])

    def test_javascript_reading_of_the_same_cases(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "Node is required")
        result = subprocess.run([node, "--test", str(Path(__file__).with_suffix(".js"))],
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_examples_in_the_specification_are_valid(self):
        text = (CONTRACT / "README.md").read_text()
        examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)```", text, re.S)]
        checks = (contract.valid_frame_file, contract.valid_channel_file,
                  contract.valid_check_in, contract.valid_response)
        self.assertEqual(len(examples), len(checks))
        for example, check in zip(examples, checks):
            self.assertTrue(check(example), check.__name__)


class WholeShow(unittest.TestCase):
    """Random publishes, seen by two frames that check in at different times."""

    def run_show(self, seed):
        rng = random.Random(seed)
        library = [{"id": f"p{i}", "bytes": 10} for i in range(40)]

        def publish(photos, seconds, restart, at):
            timing = contract.publish(versions, photos, seconds, restart, at)
            versions.append({"channel": "c", "photos": photos, "slide_seconds": seconds, **timing})

        versions = []
        publish(rng.sample(library, 12), rng.choice([10, 47, 600, 1380]), False, 100_000)
        # Each frame holds the files listed at its last check-in and every photo.
        stored = {p["id"]: 10 for p in library}
        held = [[], []]
        phase = [rng.randrange(900), rng.randrange(900)]
        publishes = {100_000 + rng.randrange(1, 40_000) for _ in range(6)}
        changes, previous = 0, None
        for now in range(100_000, 150_000):
            if now in publishes:
                photos, seconds = versions[-1]["photos"], versions[-1]["slide_seconds"]
                restart = rng.random() < 0.3
                photos = rng.sample(library, 12) if restart else (
                    rng.sample(photos, len(photos) - 2) + [p for p in library if p not in photos][:3])
                publish(photos, rng.choice([seconds, 47, 1380]), restart, now)
            shown = []
            for i in (0, 1):
                if now == 100_000 or (now + phase[i]) % 900 == 0:
                    listed = {v["version"] for v in contract.live_versions(versions, now)}
                    held[i] = [v for v in versions if v["version"] in listed]
                playing = {"playing": "c", "channels": [{"id": "c"}]}
                shown.append(contract.on_now(playing, None, "c", held[i], stored, now))
            self.assertEqual(shown[0], shown[1], (seed, now))
            here = shown[0]
            if previous and now < previous["next_change_at"]:
                self.assertEqual(here["photo"], previous["photo"], (seed, now))
            elif previous and here["version"] != previous["version"]:
                changes += 1
            previous = here
        return changes

    def test_two_frames_stay_in_step_through_publishes(self):
        self.assertGreater(sum(self.run_show(seed) for seed in range(4)), 8)

    def test_an_edit_keeps_the_next_photo_next(self):
        rng = random.Random(3)
        for _ in range(500):
            ids = [{"id": str(i), "bytes": 1} for i in range(rng.randrange(1, 30))]
            seconds, at = rng.randrange(1, 4000), rng.randrange(10_000, 90_000)
            old = {"version": 1, "effective_at": 5000, "start_at": 5000,
                   "slide_seconds": seconds, "photos": ids}
            new = ids + [{"id": "new", "bytes": 1}]
            rng.shuffle(new)
            new_seconds = rng.randrange(1, 4000)
            timing = contract.publish([old], new, new_seconds, False, at)
            due = contract.slide_at(5000, seconds, len(ids), timing["effective_at"])["index"]
            file = {**old, **timing, "channel": "c", "photos": new, "slide_seconds": new_seconds}
            frame = {"playing": "c", "channels": [{"id": "c"}]}
            shown = contract.on_now(frame, None, None, [file], {p["id"]: 1 for p in new},
                                    timing["effective_at"])
            self.assertEqual(shown["photo"], ids[due]["id"])
            self.assertGreaterEqual(timing["effective_at"], at + 1800)
            self.assertLess(timing["effective_at"], at + 1800 + seconds)


if __name__ == "__main__":
    unittest.main()
