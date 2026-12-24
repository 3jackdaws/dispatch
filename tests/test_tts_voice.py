import unittest

from voice_agent.tts import blend


class Blend(unittest.TestCase):
    """A blended voice is passed to Kokoro as its voices joined by commas, which it averages."""

    def test_plus_and_comma_blends_become_commas(self):
        self.assertEqual(blend("af_nicole+af_nova+af_nova"), "af_nicole,af_nova,af_nova")
        self.assertEqual(blend("af_nicole, af_nova"), "af_nicole,af_nova")

    def test_a_single_voice_is_unchanged(self):
        self.assertEqual(blend(" bm_george "), "bm_george")


if __name__ == "__main__":
    unittest.main()
