"""unittest for scriptHelper"""
import tempfile
import unittest
import warnings

from FabLabKasse import scriptHelper


class GetConfigTestCase(unittest.TestCase):
    def test_reads_utf8_config_without_deprecated_api(self):
        with tempfile.TemporaryDirectory() as d, warnings.catch_warnings():
            warnings.simplefilter("error")
            with open(d + "/config.ini", "w", encoding="utf8") as f:
                f.write("[general]\nname = Käse €\n")
            self.assertEqual(scriptHelper.getConfig(d + "/").get("general", "name"), "Käse €")


if __name__ == "__main__":
    unittest.main()
