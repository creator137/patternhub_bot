import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

import httpx

from app.database import Database
from app.media_repair_report import write_report
from app.models.product import ParsedProduct
from app.repair_media import product_page, repair
from app.repositories.media import MediaRepository
from app.repositories.products import ProductRepository
from app.services.images import ImageUnavailable


class RepairMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_cover_report_deduplicates_products_and_keeps_working_fallbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root / 'catalog.sqlite3')
            database.initialize()
            products = ProductRepository(database)
            media = MediaRepository(database)
            for index in (1, 2):
                url = f'https://grasser.ru/{index}.jpg'
                products.upsert_many([ParsedProduct(source='grasser', name=f'Product {index}',
                    product_url=f'https://grasser.ru/product/{index}', image_url=url)])
                media.register(str(index), url)
                media.failed(str(index), 'HTTPStatusError HTTP 404')
            with database.connect() as db:
                db.execute("UPDATE sources SET enabled=1 WHERE name='grasser'")
            media.register('cached', 'https://grasser.ru/fallback.jpg')
            media.ready('cached')
            media.failed('cached', 'ConnectTimeout')
            media.set_cover(1, 'cached')
            path = root / 'media/ca/cached-thumb.webp'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'previously encoded thumbnail')
            output = root / 'report'
            output.mkdir()
            evidence = {'id': 2, 'error': 'No downloadable gallery candidate',
                        'candidate_failures': [{'error': 'HTTPStatusError HTTP 404'}]}
            records = [{'outcome': 'unresolved', 'products': [evidence, evidence]}]
            summary = write_report(database.path, output,
                [{'url': f'https://grasser.ru/{index}.jpg'} for index in (1, 2)], records)
            self.assertEqual(summary['affected_active_products'], 2)
            self.assertEqual(summary['with_cached_cover'], 1)
            self.assertEqual(summary['missing_cover'], 1)
            self.assertEqual(summary['missing_by_category'], {'source_images_404': 1})

    async def test_dry_run_does_not_create_report_or_change_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root / 'catalog.sqlite3')
            database.initialize()
            media = MediaRepository(database)
            media.register('image', 'https://grasser.ru/photo.jpg')
            media.failed('image', 'HTTPStatusError HTTP 404')
            before = media.get('image')
            await repair(database.path, root / 'report')
            self.assertFalse((root / 'report').exists())
            self.assertEqual(media.get('image'), before)

    async def test_inactive_assets_are_reported_without_network_or_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root / 'catalog.sqlite3')
            database.initialize()
            media = MediaRepository(database)
            media.register('image', 'https://grasser.ru/photo.jpg')
            media.failed('image', 'HTTPStatusError HTTP 404')
            await repair(database.path, root / 'report', execute=True)
            records = json.loads((root / 'report/results.json').read_text())
            self.assertEqual(records[0]['outcome'], 'not_in_active_catalog')
            self.assertEqual(media.get('image')['state'], 'retry')
            await repair(database.path, root / 'report', execute=True)
            self.assertEqual(len(json.loads((root / 'report/results.json').read_text())), 1)
            records[0]['outcome'] = 'deferred_backoff'
            (root / 'report/results.json').write_text(json.dumps(records))
            await repair(database.path, root / 'report', execute=True, retry_deferred=True)
            records = json.loads((root / 'report/results.json').read_text())
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['outcome'], 'not_in_active_catalog')

    async def test_product_redirect_is_validated_before_following(self):
        requests = []
        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={'location': 'http://127.0.0.1/private'})
        async def validate(url):
            if '127.0.0.1' in url:
                raise ImageUnavailable('blocked')
        cache = AsyncMock()
        cache.validate_url.side_effect = validate
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(ImageUnavailable):
                await product_page(client, cache, 'https://grasser.ru/product/')
        self.assertEqual(requests, ['https://grasser.ru/product/'])
