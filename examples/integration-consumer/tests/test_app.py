import unittest

import app


class ApplicationTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(app.add(2, 3), 5)

    def test_classify(self):
        self.assertEqual(app.classify(0), "zero")
        self.assertEqual(app.classify(7), "positive")
        self.assertEqual(app.classify(-2), "negative")


if __name__ == "__main__":
    unittest.main()
