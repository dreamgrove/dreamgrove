import tempfile
import unittest
from pathlib import Path

from validate_apl import read_source


class ValidateAPLTest(unittest.TestCase):
    def parse(self, source):
        self.errors = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guardian.simc"
            path.write_text(source)
            return read_source(path, lambda _, line, msg: self.errors.append((line, msg)))

    def test_skip_only_complete_implicit_actions(self):
        for name in ("food", "flask", "augmentation", "snapshot_stats"):
            with self.subTest(name=name):
                lists = self.parse(
                    f"actions.precombat={name}\n"
                    f"actions=variable,name={name},value=1\n"
                    "actions+=/mangle,if=variable.\n"
                    f"actions+={name}\n"
                )
                self.assertEqual(self.errors, [])
                self.assertNotIn("precombat", lists)
                self.assertEqual(lists["default"][-1].text, f"mangle,if=variable.{name}")

    def test_empty_action_is_reported_at_its_source_line(self):
        self.parse("actions=mangle\nactions.bear=")
        self.assertEqual(self.errors, [(2, "Empty action")])

    def test_orphan_after_implicit_action_does_not_change_previous_action(self):
        lists = self.parse("actions=mangle,if=x\nactions+=/snapshot_stats\nactions+=&y")
        self.assertEqual([line for line, _ in self.errors], [3])
        self.assertEqual([a.text for a in lists["default"]], ["mangle,if=x"])

    def test_errors_point_to_their_own_continuations(self):
        self.parse(
            "actions=variable,name=sync_slot,value=1\n"
            "actions+=/mangle,if=variable.sync_slot\n"
            "# Continuation\n"
            "actions+=|variable.sync_solt=2\n"
            "actions+=&rage>&buff.x.up\n"
        )
        self.assertCountEqual(self.errors, [
            (4, "Unknown variable: sync_solt"),
            (5, "Incomplete expression in if"),
        ])

    def test_missing_variable_name(self):
        self.parse("actions=mangle,if=rage>10\nactions+=&variable.")
        self.assertEqual(self.errors, [(2, "Missing variable name")])
