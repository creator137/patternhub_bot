"""Bounded repair of a fixed retry snapshot, with an auditable per-product report."""
import argparse
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sqlite3
import time
from urllib.parse import urljoin

import httpx

from app.database import Database
from app.media_repair_report import write_report
from app.providers.registry import create_provider
from app.repositories.media import MediaRepository
from app.repositories.products import ProductRepository
from app.services.images import ImageCache, ImageUnavailable, image_key


async def product_page(client, cache, url):
    for _ in range(4):
        await cache.validate_url(url)
        async with client.stream('GET', url, follow_redirects=False) as response:
            if response.is_redirect:
                location = response.headers.get('location')
                if not location:
                    raise ValueError('Missing product redirect')
                url = urljoin(url, location)
                continue
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 4 * 1024 * 1024:
                    raise ValueError('Product page too large')
            return bytes(body).decode(response.encoding or 'utf-8', errors='replace')
    raise ValueError('Too many product redirects')


async def repair(database_path, output, *, execute=False, limit=None, retry_deferred=False,
                 retry_size_limits=False, retry_source=None):
    snapshot_path = output / 'snapshot.json'
    if snapshot_path.exists():
        snapshot = json.loads(snapshot_path.read_text())
    else:
        with sqlite3.connect(f'{database_path.as_uri()}?mode=ro', uri=True, timeout=5) as db:
            db.row_factory = sqlite3.Row
            snapshot = [dict(row) for row in db.execute(
                "SELECT * FROM media_assets WHERE state='retry' ORDER BY key")]
    if not execute:
        print(json.dumps({'dry_run': True, 'retry_assets': len(snapshot)}))
        return
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not snapshot_path.exists():
        snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2))
    report_path = output / 'results.json'
    records = json.loads(report_path.read_text()) if report_path.exists() else []
    if retry_deferred:
        records = [row for row in records if row['outcome'] != 'deferred_backoff']
    if retry_size_limits:
        records = [row for row in records if not (
            row['outcome'] == 'unresolved' and 'dimensions too large' in row['previous_error'])]
    if retry_source:
        records = [row for row in records if not (row['outcome'] == 'unresolved'
                   and any(p['source'] == retry_source for p in row['products']))]
    completed = {row['key'] for row in records}
    remaining = [row for row in snapshot if row['key'] not in completed]
    if limit is not None:
        remaining = remaining[:limit]
    database = Database(database_path)
    products = ProductRepository(database)
    media = MediaRepository(database)
    cache = ImageCache(database_path.parent / 'media', repository=media)
    gate = asyncio.Semaphore(2)

    def release_size_limit(url):
        if retry_size_limits:
            # A local decoder fix can invalidate this failure, not a server Retry-After.
            with database.connect() as db:
                db.execute("""UPDATE media_assets SET next_attempt=0 WHERE url=? AND state='retry'
                    AND last_error='ImageUnavailable: Image dimensions too large' AND lease_until<?""",
                    (url, time.time()))

    def save():
        temporary = report_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2))
        temporary.replace(report_path)
        print(json.dumps({'processed': len(records), 'target': len(snapshot),
                          'outcomes': dict(Counter(row['outcome'] for row in records))}), flush=True)

    def link_existing(entry, affected):
        for product in affected:
            # A failed secondary gallery image must not replace a working cover.
            first = (product.image_urls or (product.image_url,))[0]
            if first == entry['url'] or product.image_url == entry['url']:
                media.set_cover(product.id, entry['key'])

    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=5), trust_env=False,
            headers={'User-Agent': 'Mozilla/5.0 (compatible; allsewpattern/1.0)'}) as client:
        async def run(entry):
            async with gate:
                record = {'key': entry['key'], 'image_url': entry['url'],
                          'previous_error': entry['last_error'], 'products': []}
                try:
                    affected = await asyncio.to_thread(products.products_with_image, entry['url'])
                    if not affected:
                        record['outcome'] = 'not_in_active_catalog'
                        return record
                    await asyncio.to_thread(release_size_limit, entry['url'])
                    state = await asyncio.to_thread(media.get, entry['key'])
                    if (not retry_deferred and state and state['state'] == 'retry'
                            and state['next_attempt'] > time.time()):
                        record['outcome'] = 'deferred_backoff'
                        return record
                    try:
                        await cache.get(entry['url'], referer=entry['referer'], priority=entry['priority'])
                        await asyncio.to_thread(link_existing, entry, affected)
                        record['outcome'] = 'downloaded_original'
                        return record
                    except ImageUnavailable:
                        state = await asyncio.to_thread(media.get, entry['key'])
                        record['error'] = (state or {}).get('last_error') or 'ImageUnavailable'
                    repaired = 0
                    for product in affected:
                        item = {'id': product.id, 'source': product.source, 'name': product.name,
                                'product_url': product.product_url, 'status': 'unresolved'}
                        existing = tuple(product.image_urls or ()) or (product.image_url,)
                        candidates = tuple(url for url in existing if url and url != entry['url'])
                        page_error = None
                        try:
                            html = await product_page(client, cache, product.product_url)
                            found = create_provider(product.source).parse_gallery(html, product.product_url)
                            candidates = tuple(dict.fromkeys(tuple(found) + candidates))
                            if not found:
                                page_error = 'No product gallery found'
                        except (httpx.HTTPError, ImageUnavailable, ValueError, OSError) as exc:
                            page_error = (f'Product page HTTP {exc.response.status_code}'
                                          if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__)
                        failures = []
                        for url in candidates[:8]:
                            if url == entry['url']:
                                continue
                            try:
                                await asyncio.to_thread(release_size_limit, url)
                                await cache.get(url, referer=product.product_url, priority=100)
                                ordered = (url,) + tuple(u for u in candidates if u != url and u != entry['url'])
                                await asyncio.to_thread(products.set_gallery, product.id, ordered,
                                                        expected_url=product.product_url)
                                await asyncio.to_thread(media.set_cover, product.id, image_key(url))
                                item.update(status='repaired', replacement_url=url)
                                repaired += 1
                                break
                            except ImageUnavailable:
                                failed = await asyncio.to_thread(media.get, image_key(url))
                                failures.append({'url': url, 'error': (failed or {}).get('last_error')})
                        if item['status'] == 'unresolved':
                            item.update(error=page_error or 'No downloadable gallery candidate',
                                        candidate_failures=failures)
                        record['products'].append(item)
                    still_affected = await asyncio.to_thread(products.products_with_image, entry['url'])
                    if repaired == len(affected) and not still_affected:
                        await asyncio.to_thread(media.obsolete, entry['key'])
                    record['outcome'] = ('repaired_alternative' if repaired == len(affected)
                                         else 'partially_repaired' if repaired else 'unresolved')
                    return record
                except Exception as exc:
                    record.update(outcome='inspection_error', error=type(exc).__name__)
                    return record

        try:
            tasks = [asyncio.create_task(run(entry)) for entry in remaining]
            for task in asyncio.as_completed(tasks):
                records.append(await task)
                if len(records) % 25 == 0:
                    save()
        finally:
            await cache.aclose()
            save()
    with (output / 'unresolved.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=['id','source','name','product_url','image_url','error'])
        writer.writeheader()
        for record in records:
            for product in record['products']:
                if product['status'] == 'unresolved':
                    writer.writerow({key: product.get(key, record.get(key, '')) for key in writer.fieldnames})
    write_report(database_path, output, snapshot, records)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--retry-deferred', action='store_true',
                        help='Reinspect deferred items; download backoff and leases are still respected')
    parser.add_argument('--retry-size-limits', action='store_true',
                        help='Retry local pixel-limit failures after a decoder change, preserving leases')
    parser.add_argument('--retry-source', help='Reinspect unresolved records of one source after a parser fix')
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(repair(args.database.resolve(), args.output.resolve(), execute=args.execute,
                       limit=args.limit, retry_deferred=args.retry_deferred,
                       retry_size_limits=args.retry_size_limits, retry_source=args.retry_source))
