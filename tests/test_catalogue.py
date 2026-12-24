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

    def test_official_links_are_search_links(self):
        links = service.official_search_links("Black Clover")
        self.assertTrue(links)
        self.assertTrue(all(url.startswith("https://") for _, url in links))


if __name__ == "__main__":
    unittest.main()
