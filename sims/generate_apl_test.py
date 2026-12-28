import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class GenerateAPLTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'bear/guardian.simc'
        self.output = self.root / 'engine/class_modules/apl/druid/guardian_apl.inc'
        self.source.parent.mkdir()
        self.output.parent.mkdir(parents=True)

    def generate(self, source):
        self.source.write_text(source)
        script = Path(__file__).resolve().with_name('generate_apl.py')
        return subprocess.run([sys.executable, script, '--spec=bear', self.root],
                              cwd=self.root, capture_output=True, text=True)

    def test_continuations_keep_the_original_list_and_comment(self):
        result = self.generate(
            "# Keep this\n"
            "actions.bear=mangle,if=variable.\n"
            "actions.items=use_items\n"
            "# Continuation only\n"
            "actions.bear+=food\n"
            "actions.bear+=&rage>10\n"
            "# === Ironfur ===\n"
            "actions.bear+=/ironfur\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.output.read_text()
        self.assertIn('bear->add_action( "mangle,if=variable.food&rage>10","Keep this" );', output)
        self.assertIn('bear->add_action( "ironfur" );', output)
        self.assertEqual(output.count('->add_action('), 3)

    def test_implicit_actions_preserve_comments_without_emitting_empty_lists(self):
        result = self.generate(
            "actions.unused=food\n"
            "# Precombat\n"
            "actions.precombat=snapshot_stats\n"
            "actions.precombat+=/bear_form\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.output.read_text()
        self.assertNotIn('unused', output)
        self.assertIn('precombat->add_action( "bear_form","Precombat" );', output)
        self.assertEqual(output.count('->add_action('), 1)

    def test_invalid_input_leaves_existing_output_untouched(self):
        for line, source in [
            (1, "actions.bear=\nactions.bear+=&x"),
            (2, "actions=mangle\nactions.bear+=|x"),
            (3, "actions=mangle,if=x\nactions+=/snapshot_stats\nactions+=&y"),
        ]:
            with self.subTest(source=source):
                self.output.write_text('original')
                result = self.generate(source)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"guardian.simc:{line}:", result.stderr)
                self.assertEqual(self.output.read_text(), 'original')
