"""Tests for System/mic_gate.py — the body-wide half-duplex mic gate."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "System"))


class MicGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mic-gate-test-")
        os.environ["MIC_GATE_STATE_DIR"] = self.tmp
        import mic_gate
        self.mg = mic_gate

    def tearDown(self):
        os.environ.pop("MIC_GATE_STATE_DIR", None)

    def test_mic_allowed_when_idle(self):
        self.assertTrue(self.mg.mic_allowed())

    def test_speaking_blocks_the_mic(self):
        with self.mg.speaking(tail_s=0):
            self.assertFalse(self.mg.mic_allowed())
            self.assertFalse(self.mg.wait_for_mic(timeout_s=0.2))
        self.assertTrue(self.mg.mic_allowed())

    def test_nested_speaking_does_not_deadlock(self):
        with self.mg.speaking(tail_s=0):
            with self.mg.speaking(tail_s=0):
                self.assertFalse(self.mg.mic_allowed())
        self.assertTrue(self.mg.mic_allowed())

    def test_epoch_bumps_and_interruption_is_detected(self):
        before = self.mg.speaking_epoch()
        with self.mg.speaking(tail_s=0):
            pass
        self.assertGreater(self.mg.speaking_epoch(), before)
        self.assertTrue(self.mg.capture_was_interrupted(before))
        self.assertFalse(self.mg.capture_was_interrupted(self.mg.speaking_epoch()))

    def test_hold_while_proc_gates_until_playback_ends(self):
        proc = subprocess.Popen(["sleep", "0.4"])
        self.mg.hold_while(proc, tail_s=0)
        deadline = time.time() + 2.0
        saw_blocked = False
        while time.time() < deadline:
            if not self.mg.mic_allowed():
                saw_blocked = True
                break
            time.sleep(0.02)
        self.assertTrue(saw_blocked, "mic was never gated during playback")
        proc.wait(timeout=5)
        deadline = time.time() + 3.0
        while time.time() < deadline and not self.mg.mic_allowed():
            time.sleep(0.05)
        self.assertTrue(self.mg.mic_allowed())

    def test_process_death_releases_the_gate(self):
        code = (
            "import sys, time; sys.path.insert(0, %r); import mic_gate; "
            "ctx = mic_gate.speaking(tail_s=0); ctx.__enter__(); time.sleep(60)"
            % str(ROOT / "System")
        )
        child = subprocess.Popen([sys.executable, "-c", code])
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline and self.mg.mic_allowed():
                time.sleep(0.05)
            self.assertFalse(self.mg.mic_allowed(), "child should hold the gate")
        finally:
            child.kill()
            child.wait(timeout=5)
        deadline = time.time() + 3.0
        while time.time() < deadline and not self.mg.mic_allowed():
            time.sleep(0.05)
        self.assertTrue(self.mg.mic_allowed(), "gate must free itself when the holder dies")

    def test_self_echo_filter(self):
        self.mg.note_spoken("your folder is still on the desktop and ready")
        self.assertTrue(self.mg.is_self_echo("the folder is still on your desktop"))
        self.assertFalse(self.mg.is_self_echo("what is the weather like tomorrow morning"))
        self.assertFalse(self.mg.is_self_echo("ok"))  # too short to judge

    def test_recent_spoken_is_capped(self):
        for i in range(25):
            self.mg.note_spoken(f"utterance number {i} with enough words here")
        self.assertEqual(len(self.mg.load_recent_spoken()), 20)


if __name__ == "__main__":
    unittest.main()
