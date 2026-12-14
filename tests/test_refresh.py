import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from tempfile import TemporaryDirectory
from app.database import Database

from app.models.product import SyncStats
from app.refresh import refresh


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_does_not_hold_other_sources_and_progress_survives(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'catalog.sqlite3'
            active=peak=0;seen=[]
            async def sync(service,provider):
                nonlocal active,peak
                active+=1;peak=max(peak,active);seen.append(provider.source)
                try:
                    await asyncio.sleep(.2 if provider.source=='vikisews' else .01)
                    return SyncStats(source=provider.source,found=1,added=1,updated=0,
                                     skipped=0,unavailable=0,errors=0,complete=True,duration_seconds=.01)
                finally: active-=1
            with patch('app.refresh.load_settings',return_value=SimpleNamespace(database_path=path)), \
                 patch('app.refresh.available_providers',return_value=('vikisews','grasser','helpersew')), \
                 patch('app.refresh.create_provider',side_effect=lambda source:SimpleNamespace(source=source)), \
                 patch('app.refresh.CatalogService.synchronize',sync), \
                 patch.dict('os.environ',{'CATALOG_REFRESH_CONCURRENCY':'2','CATALOG_SOURCE_TIMEOUT_SECONDS':'.05'}):
                self.assertEqual(await refresh(),1)
            self.assertEqual(set(seen),{'vikisews','grasser','helpersew'})
            self.assertEqual(peak,2)
            status=json.loads((Path(temp)/'refresh-status.json').read_text())
            self.assertEqual(status['state'],'finished')
            self.assertEqual(status['failures'],1)
            self.assertEqual(status['sources']['vikisews']['state'],'failed')
            self.assertEqual(status['sources']['grasser']['state'],'complete')
            self.assertTrue(list((Path(temp)/'backups').glob('catalog-*.sqlite3')))

    async def test_incomplete_source_is_reported_without_hiding_success(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'catalog.sqlite3'
            async def sync(service,provider):
                return SyncStats(source=provider.source,found=1,added=1,updated=0,skipped=0,
                    unavailable=0,errors=0,complete=provider.source!='grasser',duration_seconds=.01)
            with patch('app.refresh.load_settings',return_value=SimpleNamespace(database_path=path)), \
                 patch('app.refresh.available_providers',return_value=('grasser','helpersew')), \
                 patch('app.refresh.create_provider',side_effect=lambda source:SimpleNamespace(source=source)), \
                 patch('app.refresh.CatalogService.synchronize',sync), \
                 patch.dict('os.environ',{'CATALOG_REFRESH_CONCURRENCY':'1','CATALOG_SOURCE_TIMEOUT_SECONDS':'1'}):
                self.assertEqual(await refresh(),1)
            status=json.loads((Path(temp)/'refresh-status.json').read_text())
            self.assertEqual(status['sources']['grasser']['state'],'incomplete')
            self.assertEqual(status['sources']['helpersew']['state'],'complete')


class ExistingRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_sources_are_skipped_and_backup_is_created(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            database = Database(path)
            database.initialize()
            with database.connect() as db:
                db.execute("UPDATE sources SET enabled=0 WHERE name='grasser'")
            synchronize = AsyncMock(return_value=SyncStats(source='test',found=0,added=0,updated=0,skipped=0,unavailable=0,errors=0,complete=True,duration_seconds=0))
            with patch("app.refresh.load_settings", return_value=SimpleNamespace(database_path=path)), \
                 patch("app.refresh.available_providers", return_value=("vikisews", "grasser")), \
                 patch("app.refresh.create_provider", side_effect=lambda name: name), \
                 patch("app.refresh.CatalogService", return_value=SimpleNamespace(synchronize=synchronize)):
                self.assertEqual(await refresh(), 0)
            synchronize.assert_awaited_once_with("vikisews")
            backup = next((Path(directory) / "backups").glob("*.sqlite3"))
            with Database(backup).connect() as db:
                from app.suppliers import supplier_definitions
                self.assertEqual(db.execute("SELECT COUNT(*) FROM sources").fetchone()[0], len(supplier_definitions()))

    async def test_source_failure_does_not_stop_other_sources(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            synchronize = AsyncMock(side_effect=[TimeoutError(), SyncStats(source='test',found=0,added=0,updated=0,skipped=0,unavailable=0,errors=0,complete=True,duration_seconds=0)])
            with patch("app.refresh.load_settings", return_value=SimpleNamespace(database_path=path)), \
                 patch("app.refresh.available_providers", return_value=("vikisews", "grasser")), \
                 patch("app.refresh.create_provider", side_effect=lambda name: name), \
                 patch("app.refresh.CatalogService", return_value=SimpleNamespace(synchronize=synchronize)):
                self.assertEqual(await refresh(), 1)
            self.assertEqual([call.args[0] for call in synchronize.await_args_list], ["vikisews", "grasser"])
