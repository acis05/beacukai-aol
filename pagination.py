from accurate_read import PreviewError

class Pagination:
    def __init__(self, get, path):
        self.get, self.path = get, path
        self.seen = set()
        self.duplicates = 0

    def read(self, page, params):
        for attempt in range(3):
            result = self.get(self.path, dict(params, **{'sp.page': page, 'sp.pageSize': 20, 'sp.sort': 'id|asc'}))
            try:
                entries, count = result['d'], int(result['sp']['pageCount'])
                if not isinstance(entries, list) or count < 0 or (not entries and (page < count or (page > 1 and page <= count))):
                    raise ValueError()
                if any(not isinstance(e, dict) or e.get('id') is None for e in entries):
                    raise ValueError()
            except (KeyError, TypeError, ValueError):
                raise PreviewError(f'{self.path}: pagination tidak valid, halaman {page}') from None
            unique = {}
            for entry in entries:
                rid = str(entry['id'])
                if rid not in self.seen:
                    unique.setdefault(rid, entry)
            if entries and not unique:
                continue
            self.duplicates += len(entries) - len(unique)
            self.seen.update(unique)
            return list(unique.values()), count
        raise PreviewError(f'{self.path}: halaman {page} berulang setelah 3 percobaan; ID {entries[0]["id"]}; data belum lengkap')
