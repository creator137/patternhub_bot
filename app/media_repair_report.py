"""Report remaining active product covers separately from historical asset failures."""
from collections import Counter
import csv
import json
from pathlib import Path
import sqlite3


def write_report(database_path: Path, output: Path, snapshot: list, records: list):
    urls = {row['url'] for row in snapshot}
    product_evidence = {p['id']: p for row in records for p in row['products']}
    with sqlite3.connect(f'{database_path.as_uri()}?mode=ro', uri=True, timeout=5) as db:
        db.row_factory = sqlite3.Row
        assets = {row['url']: dict(row) for row in db.execute(
            'SELECT url,last_error FROM media_assets')}
        products = db.execute("""SELECT p.id,p.name,p.source,p.product_url,p.image_url,p.image_urls,
                a.key AS cache_key,a.state AS cache_state,a.last_success
            FROM products p JOIN sources s ON s.name=p.source
            LEFT JOIN product_media_cache c ON c.product_id=p.id
            LEFT JOIN media_assets a ON a.key=c.asset_key
            WHERE p.is_available=1 AND s.enabled=1""").fetchall()
    missing = []
    affected = 0
    for product in products:
        gallery = json.loads(product['image_urls'] or '[]')
        if (product['id'] not in product_evidence and product['image_url'] not in urls
                and not any(url in urls for url in gallery)):
            continue
        affected += 1
        key = product['cache_key']
        path = database_path.parent / 'media' / key[:2] / f'{key}-thumb.webp' if key else None
        if (path and product['last_success'] and product['cache_state'] != 'evicted'
                and path.is_file()):
            continue
        evidence = product_evidence.get(product['id'], {})
        original_error = assets.get(product['image_url'], {}).get('last_error') or ''
        candidate_errors = Counter(item.get('error') or 'Deferred or leased'
                                   for item in evidence.get('candidate_failures', []))
        page_error = evidence.get('error', '')
        category = 'needs_manual_review'
        if page_error in {'Product page HTTP 404', 'Product page HTTP 410'}:
            category = 'product_page_missing'
        elif '403' in page_error or '403' in original_error:
            category = 'source_denied_access'
        elif 'dimensions too large' in original_error:
            category = 'safety_limit'
        elif 'Timeout' in original_error:
            category = 'temporary_network_error'
        elif ('404' in original_error and candidate_errors
              and all('HTTP 404' in error for error in candidate_errors)):
            category = 'source_images_404'
        elif 'UnidentifiedImageError' in original_error:
            category = 'source_invalid_image'
        elif 'Untrusted image host' in original_error:
            category = 'host_not_approved'
        missing.append({name: product[name] for name in ('id','source','name','product_url','image_url')} | {
            'category': category, 'original_error': original_error, 'page_error': page_error,
            'candidate_errors': dict(candidate_errors)})
    summary = {'snapshot_assets': len(snapshot), 'processed_assets': len(records),
               'outcomes': dict(Counter(row['outcome'] for row in records)),
               'affected_active_products': affected, 'with_cached_cover': affected - len(missing),
               'missing_cover': len(missing),
               'missing_by_source': dict(Counter(row['source'] for row in missing)),
               'missing_by_category': dict(Counter(row['category'] for row in missing)),
               'limitation': 'Current observed availability, not proof that a source will never restore images.'}
    (output / 'current-cover-report.json').write_text(
        json.dumps({'summary': summary, 'missing': missing}, ensure_ascii=False, indent=2))
    with (output / 'missing-covers.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            'id','source','name','product_url','image_url','category','original_error','page_error'])
        writer.writeheader()
        writer.writerows({key: row[key] for key in writer.fieldnames} for row in missing)
    print(json.dumps({'cover_report': summary}), flush=True)
    return summary
