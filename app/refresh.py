"""Bounded catalog refresh, source progress and a consistent pre-import backup."""
import asyncio
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
import json
import logging
import os
import sqlite3

from app.config import load_settings
from app.database import Database
from app.providers.registry import available_providers, create_provider
from app.repositories.products import ProductRepository
from app.services.catalog import CatalogService


def timestamp():
    return datetime.now(timezone.utc).isoformat()


async def refresh() -> int:
    config = load_settings(require_token=False)
    concurrency = int(os.getenv('CATALOG_REFRESH_CONCURRENCY', '1'))
    timeout = float(os.getenv('CATALOG_SOURCE_TIMEOUT_SECONDS', '3600'))
    if not 1 <= concurrency <= 4 or timeout <= 0:
        raise ValueError('Invalid refresh concurrency or source timeout')
    database = Database(config.database_path)
    database.initialize()
    backup_dir = config.database_path.parent / 'backups'
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    with closing(sqlite3.connect(backup_dir / f'catalog-{stamp}.sqlite3')) as target:
        with database.connect() as source:
            source.backup(target)
    for old in sorted(backup_dir.glob('catalog-*.sqlite3'))[:-7]:
        old.unlink()
    service = CatalogService(ProductRepository(database))
    with database.connect() as db:
        enabled = {row[0] for row in db.execute('SELECT name FROM sources WHERE enabled=1')}
    sources = [source for source in available_providers() if source in enabled]
    progress = {'state':'running', 'started_at':timestamp(), 'concurrency':concurrency,
                'sources':{source:{'state':'pending'} for source in sources}}
    destination = config.database_path.parent / 'refresh-status.json'

    def save():
        temp = destination.with_suffix('.json.tmp')
        temp.write_text(json.dumps(progress, ensure_ascii=False, indent=2))
        temp.replace(destination)

    save()
    gate = asyncio.Semaphore(concurrency)

    async def run(source):
        async with gate:
            entry = progress['sources'][source]
            entry.update(state='running', started_at=timestamp())
            save()
            try:
                result = await asyncio.wait_for(service.synchronize(create_provider(source)), timeout)
                failed = bool(result.errors or not result.complete)
                entry.update(state='incomplete' if failed else 'complete', result=asdict(result))
                logging.info('Refresh result: %s', result)
            except asyncio.CancelledError:
                entry.update(state='interrupted', finished_at=timestamp())
                save()
                raise
            except Exception as exc:
                failed = True
                entry.update(state='failed', error=type(exc).__name__)
                logging.error('Refresh failed for %s: %s', source, type(exc).__name__)
            entry['finished_at'] = timestamp()
            save()
            return failed

    try:
        failures = sum(await asyncio.gather(*(run(source) for source in sources)))
    except BaseException:
        progress.update(state='interrupted', finished_at=timestamp())
        save()
        raise
    progress.update(state='finished', finished_at=timestamp(), failures=failures)
    save()
    return int(bool(failures))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    raise SystemExit(asyncio.run(refresh()))
