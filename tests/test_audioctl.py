import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch, call

loader = SourceFileLoader("audioctl", str(Path(__file__).resolve().parents[1] / "scripts/audioctl"))
audio = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(audio)


def headset(label="Headset", mac="00:11:22:33:44:55"):
    return dict(
        name="bluez_card." + mac.replace(":", "_"),
        label=label,
        address=mac,
        profile="a2dp_sink",
        profiles={"a2dp_sink": {"sinks": 1}, "handsfree_head_unit": {"sources": 1, "sinks": 1}},
    )


class Profiles(unittest.TestCase):
    def setUp(self):
        self.d = headset()
        self.other = headset("Headset B", "00:11:22:33:44:66")
        self.state = dict(devices=[self.d, self.other], sink={"address": self.other["address"]})

    def test_select(self):
        self.assertIs(audio.selected(self.state), self.other)
        self.assertIs(audio.selected(self.state, "headset"), self.d)
        self.assertIs(audio.selected(self.state, "set B"), self.other)
        self.assertIs(audio.selected(self.state, self.d["address"]), self.d)

    def test_ambiguous(self):
        self.state["sink"] = None
        for selector in (None, "set", "missing"):
            with self.assertRaises(audio.AudioError):
                audio.selected(self.state, selector)

    def test_disconnected(self):
        with self.assertRaises(audio.AudioError):
            audio.selected(dict(devices=[], sink=None))

    def test_alternate_names(self):
        self.d.update(
            profile="headset-head-unit-msbc",
            profiles={
                "a2dp-sink": {"priority": 2},
                "a2dp-sink-sbc": {"priority": 1},
                "a2dp-sink-other": {"priority": 4, "available": False},
            },
        )
        self.assertEqual(audio.target(self.d, "toggle"), "a2dp-sink")
        self.assertEqual(audio.mode("headset_head_unit"), "call")
        self.assertEqual(
            audio.address({"name": "bluez_output.00_11_22_33_44_55.1"}), self.d["address"]
        )

    @patch.object(audio, "run")
    def test_idempotent(self, run):
        audio.switch(self.d, "media")
        run.assert_not_called()

    @patch.object(audio, "run")
    def test_unavailable_and_unsupported(self, run):
        for profiles in ({"handsfree_head_unit": {"available": False}}, {"a2dp_sink": {}}):
            self.d["profiles"] = profiles
            with self.assertRaises(audio.AudioError):
                audio.switch(self.d, "call")
        run.assert_not_called()

    @patch.object(audio, "run")
    @patch.object(audio, "snapshot")
    def test_wait_for_mic_without_forcing_routing(self, snapshot, run):
        changed = dict(self.d, profile="handsfree_head_unit")
        state = dict(devices=[changed], sinks=[changed])
        snapshot.side_effect = [dict(state, sources=[]), dict(state, sources=[changed])]
        self.assertEqual(audio.switch(self.d, "toggle"), changed)
        run.assert_called_once_with("pactl", "set-card-profile", self.d["name"], changed["profile"])

    @patch.object(audio, "run")
    @patch.object(audio, "cards")
    @patch.object(audio, "wait_for", side_effect=audio.AudioError("timeout"))
    def test_rollback(self, wait, cards, run):
        cards.return_value = [dict(self.d, profile="handsfree_head_unit")]
        with self.assertRaisesRegex(audio.AudioError, "rollback"):
            audio.switch(self.d, "call")
        self.assertEqual(
            run.call_args, call("pactl", "set-card-profile", self.d["name"], "a2dp_sink")
        )

    @patch.object(audio, "run")
    @patch.object(audio, "query", return_value=[{"corked": False}])
    def test_capture(self, query, run):
        with self.assertRaisesRegex(audio.AudioError, "Capture"):
            audio.recover(self.d, False)
        run.assert_not_called()

    @patch.object(audio, "run")
    @patch.object(audio, "cards")
    def test_recover(self, cards, run):
        cards.side_effect = [[self.other], [self.d, self.other]]
        self.assertEqual(audio.recover(self.d, True), self.d)
        self.assertEqual(
            run.call_args_list,
            [
                call("bluetoothctl", "disconnect", self.d["address"], timeout=15),
                call("bluetoothctl", "connect", self.d["address"], timeout=25),
            ],
        )

    def test_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_RUNTIME_DIR=tmp):
            with audio.lock(), self.assertRaises(audio.AudioError), audio.lock():
                pass


if __name__ == "__main__":
    unittest.main()
