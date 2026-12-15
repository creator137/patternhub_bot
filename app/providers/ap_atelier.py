"""Read-only AP ATELIER storefront catalog."""
from dataclasses import replace

from app.providers.public_http import CatalogFetchError
from app.providers.public_stores import PublicStoreProvider
from app.providers.store_common import money, product_from_values


class APAtelierProvider(PublicStoreProvider):
    async def crawl(self, http):
        categories = (await http.get(self.base_url + '/categories')).json()
        listing = (await http.get(self.base_url + '/products')).json()
        rows = listing['items']
        if not isinstance(rows, list) or len(rows) != int(listing['total']):
            raise CatalogFetchError('AP ATELIER catalog returned a partial page')
        labels = {str(category['id']): category['label'] for category in categories}
        products, seen = [], set()
        for row in rows:
            key = str(row['id'])
            if not key.isdigit() or key in seen:
                raise CatalogFetchError('AP ATELIER duplicate or invalid product ID')
            seen.add(key)
            if row['product_type'] != 'pattern':
                self.add(products, None)
                continue
            regular, sale = money(row.get('price')), money(row.get('sale_price'))
            discounted = sale is not None and regular is not None and sale < regular
            product = product_from_values(
                self.config, key=key, name=row['title'], url=f'{self.base_url}/?view=product&product={key}',
                categories=[labels.get(str(cid), '') for cid in row.get('category_ids', ())],
                images=[row.get('image_url'), row.get('hover_image_url')], currency='RUB',
                price=sale if discounted else regular, old_price=regular if discounted else None,
                available=not row.get('is_announcement'),
            )
            self.add(products, replace(product, source_new_badge=bool(row.get('is_new'))) if product else None)
        return products
