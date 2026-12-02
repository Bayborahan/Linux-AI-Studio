import os
import tempfile
import unittest
from core.rag_manager import RAGManager


class TestRAGManager(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._td.name, "rag_test.db")
        self.rag = RAGManager(db_path=self.db_path)

    def tearDown(self):
        self._td.cleanup()

    def test_add_query_and_clear_lifecycle(self):
        doc_path = os.path.join(self._td.name, "notes.md")
        with open(doc_path, "w", encoding="utf-8") as f:
            f.write(
                "# Linux AI Studio Mimari Notları\n\n"
                "Vulkan hızlandırıcı AMD Radeon 780M iGPU üzerinde paylaşımlı GTT belleği ile çalışır.\n"
                "Müzik stüdyosu ACE-Step 1.5 ve YuE 2 motorlarını yerel olarak yürütür.\n"
            )

        added = self.rag.add_file(doc_path)
        self.assertGreaterEqual(added, 1)

        rows, total_chunks = self.rag.get_summary()
        self.assertEqual(len(rows), 1)
        self.assertEqual(total_chunks, added)

        hits = self.rag.query_relevant_chunks("Radeon Vulkan GTT")
        self.assertTrue(len(hits) >= 1)
        self.assertEqual(hits[0][0], "notes.md")

        aug, used = self.rag.build_augmented_prompt("ACE-Step müzik motoru nedir?")
        self.assertIn("notes.md", used)
        self.assertIn("ACE-Step", aug)

        self.rag.clear_all()
        rows_after, total_after = self.rag.get_summary()
        self.assertEqual(rows_after, [])
        self.assertEqual(total_after, 0)

    def test_unsupported_extension_ignored(self):
        bin_path = os.path.join(self._td.name, "archive.bin")
        with open(bin_path, "wb") as f:
            f.write(b"\x00\x01\x02\x03" * 20)
        self.assertEqual(self.rag.add_file(bin_path), 0)

    def test_like_wildcard_characters_safe(self):
        self.rag.has_fts5 = False
        doc_path = os.path.join(self._td.name, "code.py")
        with open(doc_path, "w", encoding="utf-8") as f:
            f.write("def my_special_func_name():\n    return 'vulkan_backend_ready'\n")
        self.rag.add_file(doc_path)
        hits = self.rag.query_relevant_chunks("my_special_func_name")
        self.assertEqual(len(hits), 1)


if __name__ == "__main__":
    unittest.main()
