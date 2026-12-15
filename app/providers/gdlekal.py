"""GD Lekal's public product sitemap and structured product pages."""
import json
import re
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from app.providers.public_http import CatalogFetchError
from app.providers.store_common import money, product_from_values
from app.providers.wordpress_catalog import WordPressSitemapProvider


class GDLekalProvider(WordPressSitemapProvider):
    def parse_detail(self, html, url):
        soup = BeautifulSoup(html, 'html.parser')
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or '')
            except ValueError:
                continue
            if isinstance(data, dict) and data.get('@type') == 'Product' and data.get('sku'):
                break
        else:
            raise CatalogFetchError('GD Lekal product schema missing')
        offer = data['offers']
        canonical = soup.select_one('link[rel="canonical"][href]')
        target = canonical['href'] if canonical else url
        if urlsplit(target).hostname != urlsplit(self.base_url).hostname:
            raise CatalogFetchError('GD Lekal product URL changed origin')
        section = urlsplit(url).path.split('/')[2]
        audience = {'zhenskie-vyikrojki':'женские', 'vyikrojki-muzhskoj-odezhdyi':'мужские',
                    'detskie-vyikrojki':'детские', 'unisex':'unisex'}.get(section, '')
        return product_from_values(
            self.config, key=data['sku'], name=data['name'], url=target, categories=[audience],
            price=money(offer['price']), currency=offer['priceCurrency'],
            images=data.get('image', ()), description=data.get('description'),
            available=not re.search(r'(?:OutOfStock|Discontinued)$', offer.get('availability', '')),
        )
