import pathlib, unittest
class Scaffold(unittest.TestCase):
    def test_contract_exists(self):
        self.assertTrue(pathlib.Path("CONTRACT.md").exists())
if __name__ == "__main__":
    unittest.main()
