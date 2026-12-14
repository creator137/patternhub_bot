"""Audited supplier directory, independent of product import implementation."""
from functools import lru_cache
import json
from pathlib import Path


SPECIALIZATIONS = {
    'general':'Выкройки одежды', 'lingerie':'Нижнее бельё', 'kids':'Детские выкройки',
    'bags':'Сумки', 'pets':'Для животных',
}


@lru_cache(maxsize=1)
def supplier_definitions():
    return tuple(json.loads((Path(__file__).parent / 'providers' / 'suppliers.json').read_text()))


def supplier_definition(source):
    return next((dict(item) for item in supplier_definitions() if item['source'] == source), None)


DIRECTORY_REVISION = 'suppliers.client.20261214.v1'


def synchronize_client_directory(connection):
    """Apply an explicit client list once; later admin edits remain authoritative.

    Source codes and products are preserved. Removed managed sources are hidden,
    while separately added administrator sources are left untouched.
    """
    if connection.execute('SELECT 1 FROM settings WHERE key=?', (DIRECTORY_REVISION,)).fetchone():
        return
    connection.execute('SAVEPOINT client_directory')
    try:
        connection.executemany('''UPDATE sources SET display_name=?,base_url=?,
            catalog_url=?,specialization=?,enabled=?,updated_at=CURRENT_TIMESTAMP WHERE name=?''',
            [(s['display_name'],s['base_url'],s['catalog_url'],s['specialization'],int(s['enabled']),s['source'])
             for s in supplier_definitions()])
        connection.execute('INSERT INTO settings(key,value) VALUES(?,?)', (DIRECTORY_REVISION,'1'))
        connection.execute('RELEASE client_directory')
    except BaseException:
        connection.execute('ROLLBACK TO client_directory')
        connection.execute('RELEASE client_directory')
        raise
