import tempfile
import unittest
from pathlib import Path

import series_engine


class SegmentPayloadTests(unittest.TestCase):
    def valid_payload(self):
        narration = ("Boruto avance avec prudence et observe attentivement les mouvements de ses adversaires. " * 12).strip()
        return {
            "narration": narration,
            "scenes": [
                "Boruto avance dans une rue déserte sous une lumière froide.",
                "Sarada rejoint Boruto et lui indique le chemin à suivre.",
                "Mitsuki observe la scène depuis le toit d'un bâtiment voisin.",
                "Boruto et Sarada poursuivent leur progression ensemble.",
            ],
            "checkpoint": "Boruto et Sarada quittent la rue et se dirigent vers le bâtiment.",
        }

    def test_valid_payload_is_trimmed(self):
        payload = self.valid_payload()
        payload["narration"] = "  " + payload["narration"] + "  "
        payload["scenes"][0] = "  " + payload["scenes"][0] + "  "
        result = series_engine.validate_segment_payload(payload)
        self.assertEqual(result["narration"], payload["narration"].strip())
        self.assertEqual(result["scenes"][0], payload["scenes"][0].strip())
        self.assertEqual(len(result["scenes"]), 4)

    def test_rejects_wrong_number_of_scenes(self):
        payload = self.valid_payload()
        payload["scenes"] = payload["scenes"][:3]
        with self.assertRaisesRegex(ValueError, "4 scènes"):
            series_engine.validate_segment_payload(payload)

    def test_rejects_non_text_scene(self):
        payload = self.valid_payload()
        payload["scenes"][2] = None
        with self.assertRaisesRegex(ValueError, "scène 3"):
            series_engine.validate_segment_payload(payload)

    def test_rejects_missing_checkpoint(self):
        payload = self.valid_payload()
        payload["checkpoint"] = " "
        with self.assertRaisesRegex(ValueError, "reprise"):
            series_engine.validate_segment_payload(payload)

    def test_rejects_unreasonable_narration_length(self):
        payload = self.valid_payload()
        payload["narration"] = "Texte trop court."
        with self.assertRaisesRegex(ValueError, "longueur"):
            series_engine.validate_segment_payload(payload)


class SeriesProgressTests(unittest.TestCase):
    def test_progress_is_separate_per_user_and_manga(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "series.sqlite3"
            series_engine.save_series(db, 101, "Black Clover", 2, "Asta découvre un nouvel indice.")
            series_engine.save_series(db, 101, "Boruto", 1, "Boruto quitte le village.")
            series_engine.save_series(db, 202, "Black Clover", 1, "Un autre lecteur commence.")
            black_clover = series_engine.get_series(db, 101, "Black Clover")
            boruto = series_engine.get_series(db, 101, "Boruto")
            other_user = series_engine.get_series(db, 202, "Black Clover")
            self.assertEqual((black_clover["part"], black_clover["checkpoint"]), (2, "Asta découvre un nouvel indice."))
            self.assertEqual((boruto["part"], boruto["checkpoint"]), (1, "Boruto quitte le village."))
            self.assertEqual(other_user["checkpoint"], "Un autre lecteur commence.")
            self.assertEqual(len(series_engine.list_series(db, 101)), 2)


if __name__ == "__main__":
    unittest.main()
