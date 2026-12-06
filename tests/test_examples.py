import glob
import os
import shlex
import unittest
from pathlib import Path

from engram_bridge import config
from tests.support import Base

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


class Examples(unittest.TestCase):
    def test_every_example_loads(self):
        paths = sorted(glob.glob(os.path.join(EXAMPLES, "*.json")))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(example=os.path.basename(path)):
                cfg = config.load(path)
                self.assertTrue(cfg.targets)

    def test_multimachine_guide_includes_explicit_download(self):
        guide = (Path(__file__).resolve().parents[1] / "docs" / "guide.md").read_text()
        recipe = guide.split("**The other machine has no main cloud of its own**", 1)[1]
        recipe = recipe.split("**Both machines", 1)[0]
        self.assertIn("engram sync --cloud --import --project PROJECT", recipe)


if __name__ == "__main__":
    unittest.main()


class GuideQuickStart(Base):
    """The guide's quick start, followed in order, still has a routed project to run."""

    def test_primary_routing_example_still_has_a_project_to_run(self):
        self.write_config([self.target("personal", "tA")])
        guide = (Path(__file__).resolve().parents[1] / "docs" / "guide.md").read_text()
        for heading in ("## 5. Route projects", "## 6. Run it"):
            block = guide.split(heading, 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
            for line in block.splitlines():
                argv = shlex.split(line, comments=True)
                if argv[:1] != ["engram-bridge"] or argv[1] not in {"add", "list", "remove", "run"}:
                    continue
                rc, out, err = self.cli(*argv[1:])
                self.assertEqual((rc, err), (0, ""), line)
                if argv[1] == "run":
                    self.assertIn("personal/my-side-project:", out, line)

