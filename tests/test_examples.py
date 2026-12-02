import glob
import os
import unittest

from engram_bridge import config

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")


class Examples(unittest.TestCase):
    def test_every_example_loads(self):
        paths = sorted(glob.glob(os.path.join(EXAMPLES, "*.json")))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(example=os.path.basename(path)):
                cfg = config.load(path)
                self.assertTrue(cfg.targets)


if __name__ == "__main__":
    unittest.main()
