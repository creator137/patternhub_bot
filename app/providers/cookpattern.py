"""Cookpattern's public catalog data embedded in server-rendered Next.js pages."""
import json
import re

from bs4 import BeautifulSoup

from app.providers.public_http import CatalogFetchError
from app.providers.public_stores import PublicStoreProvider
from app.providers.store_common import money, product_from_values


class CookpatternProvider(PublicStoreProvider):
    @staticmethod
    def catalog_data(html):
        for script in BeautifulSoup(html, 'html.parser').find_all('script'):
            content = (script.string or '').strip()
            match = re.fullmatch(r'self\.__next_f\.push\((.*)\);?', content, re.S)
            if not match or 'initialData' not in content:
                continue
            chunk = json.loads(match[1])
            if len(chunk) < 2 or not isinstance(chunk[1], str):
                continue
            marker = re.search(r'"initialData"\s*:\s*(?=\{)', chunk[1])
            if marker:
                data, _ = json.JSONDecoder().raw_decode(chunk[1][marker.end():])
                if {'categories', 'items', 'total', 'page', 'pages'} <= data.keys():
                    return data
        raise CatalogFetchError('Cookpattern catalog data missing')

    async def crawl(self, http):
        products, seen = [], set()
        expected = None
        for page in range(1, self.max_pages + 1):
            suffix = '' if page == 1 else f'?page={page}'
            response = await http.get(self.config['catalog_url'] + suffix)
            data = self.catalog_data(response.text)
            snapshot = int(data['total']), int(data['pages'])
            if expected is None:
                expected = snapshot
            if expected != snapshot or int(data['page']) != page or not data['items']:
                raise CatalogFetchError('Cookpattern pagination changed')
            categories = {str(row['category_id']): row['name'] for row in data['categories']}
            for row in data['items']:
                key = str(row['sku_id'])
                if not key.isdigit() or key in seen:
                    raise CatalogFetchError('Cookpattern repeated or invalid product ID')
                seen.add(key)
                category = categories.get(str(row['category_id']), '')
                if category == 'Видеокурсы':
                    self.add(products, None)
                    continue
                self.add(products, product_from_values(
                    self.config, key=key, name=row['name'], url=f'{self.base_url}/shop/{key}',
                    price=money(row['price']), old_price=money(row.get('old_price')),
                    currency=row['currency'], categories=[category], images=row.get('images', ()),
                ))
            if page == expected[1]:
                if len(seen) != expected[0]:
                    raise CatalogFetchError('Cookpattern catalog count mismatch')
                return products
        raise CatalogFetchError('Cookpattern page limit')
