import tempfile
import unittest
from pathlib import Path

from catalogue import service


class CatalogueTests(unittest.TestCase):
    def test_normalize_classifies_japanese_and_korean_titles(self):
        jp = service.normalize({
            "id": 1, "title": {"english": "Black Clover"},
            "countryOfOrigin": "JP", "siteUrl": "https://anilist.co/manga/1",
            "description": "A story", "genres": ["Action"]
        })
        kr = service.normalize({
            "id": 2, "title": {"english": "Solo Leveling"},
            "countryOfOrigin": "KR", "siteUrl": "https://anilist.co/manga/2"
        })
        self.assertEqual(jp["media_type"], "manga")
        self.assertEqual(kr["media_type"], "manhwa/webtoon")

    def test_favourites_are_saved_per_user(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "test.sqlite3")
            work = {
                "id": 10, "title": "Black Clover",
                "media_type": "manga", "url": "https://anilist.co/manga/10"
            }
            service.save_favourite(db, 100, work)
            self.assertEqual(len(service.list_favourites(db, 100)), 1)
            self.assertEqual(service.list_favourites(db, 200), [])

    def test_official_links_match_work_type(self):
        manga = service.official_search_links("Black Clover", "manga")
        manhwa = service.official_search_links("Solo Leveling", "manhwa/webtoon")
        self.assertEqual(len(manga), 1)
        self.assertIn("mangaplus.shueisha.co.jp", manga[0][1])
        self.assertEqual(len(manhwa), 1)
        self.assertIn("/en/search?keyword=Solo+Leveling", manhwa[0][1])
        self.assertEqual(service.official_search_links("Other", "œuvre"), [])

    def test_format_results_shows_metadata_and_availability_disclaimer(self):
        result = service.format_results([{
            "title": "Solo Leveling", "media_type": "manhwa/webtoon",
            "format": "MANGA", "origin": "KR", "status": "FINISHED",
            "year": 2018, "chapters": 200, "authors": ["Chugong"],
            "genres": ["Action"], "description": "A hunter story",
            "url": "https://anilist.co/manga/1"
        }])
        self.assertIn("Origine : KR", result)
        self.assertIn("Auteur(s) : Chugong", result)
        self.assertIn("Disponibilité officielle : non vérifiée", result)

    def test_progress_is_saved_and_listed_per_user(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "test.sqlite3")
            service.set_progress(db, 100, 1, "Solo Leveling", "25")
            self.assertEqual(service.list_progress(db, 100)[0][2], "25")
            self.assertEqual(service.list_progress(db, 200), [])



if __name__ == "__main__":
    unittest.main()
