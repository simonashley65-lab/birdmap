#!/usr/bin/env python3
"""
build_data.py: regenerates the files in data/ for Birdmap.

Run it from the birdmap folder in Terminal. It only needs the Python that
comes with macOS (no extra installs). Your eBird API key goes in a file
called .ebird-key in the birdmap folder; .gitignore keeps it off GitHub.

  python3 build_data.py taxonomy
      Refreshes data/taxonomy.json from eBird (the British species list,
      with UK English names, taxonomic order and family).

  python3 build_data.py lists ~/Downloads/MyEBirdData.csv
      Rebuilds data/yearlist.json (this year) and data/lifelist.json (all
      time) from your eBird "Download My Data" file. Only UK checklists count.
      Add --year 2027 to build a different year's list.

  python3 build_data.py birdguides ~/Downloads/sightings.html
      Adds BirdGuides reports from a saved BirdGuides sightings page to the
      snapshot in data/regions.json. Save the page in Safari with
      File > Save As..., Format "Page Source". You can give several files.
      Reports older than 10 days are dropped.

  python3 build_data.py check
      Prints a short summary of what is in each data file.

Region set-up (place names, areas, coastline, BirdGuides site positions) lives
in data/regions.json and is never changed by this script, apart from the
BirdGuides snapshot ("bg") inside each region.
"""
import csv, datetime as dt, html.parser, json, re, sys, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / 'data'
API = 'https://api.ebird.org/v2'


KEYFILE = HERE / '.ebird-key'   # private: listed in .gitignore, so it never goes to GitHub


def api_key():
    import os
    key = os.environ.get('EBIRD_API_KEY', '').strip()
    if not key and KEYFILE.exists():
        key = KEYFILE.read_text(encoding='utf-8').strip()
    if not key:
        sys.exit('No eBird API key found. Put your key on its own in a file called .ebird-key '
                 'in the birdmap folder (it is never uploaded to GitHub).')
    return key


def ebird(path):
    req = urllib.request.Request(API + path, headers={'X-eBirdApiToken': api_key()})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except OSError as e:
        sys.exit(f'Could not reach eBird ({e}). Check you are online and try again.')


def load(name):
    return json.loads((DATA / name).read_text(encoding='utf-8'))


# Written in exactly the same layout as the existing files, so GitHub Desktop
# only shows real changes.
def save(name, obj):
    if name == 'taxonomy.json':
        s = json.dumps(obj, separators=(',', ':'))
    elif name == 'regions.json':
        s = json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
    else:
        s = json.dumps(obj)
    (DATA / name).write_text(s, encoding='utf-8')
    print(f'  wrote data/{name}')


# ---------------------------------------------------------------- taxonomy
# Codes the app relies on that are not on the GB species list
EXTRA = {'alcid1', 'lrgshe1', 'barshe2', 'subwar1'}


def build_taxonomy():
    print('Fetching eBird taxonomy (UK English names)...')
    full = ebird('/ref/taxonomy/ebird?fmt=json&locale=en_UK')
    gb = set(ebird('/product/spplist/GB'))
    # keep anything the current data already points at, so nothing goes missing
    used = set(EXTRA)
    for f in ('yearlist.json', 'lifelist.json'):
        try:
            used |= set(load(f)['codes'])
        except FileNotFoundError:
            pass
    for reg in load('regions.json'):
        for r in reg['bg']['records']:
            used.add(r['key'].split('|')[0])
    rows = [{'c': t['speciesCode'], 'n': t['comName'], 's': t['sciName'],
             'o': t['taxonOrder'], 'f': t.get('familyComName', '')}
            for t in full if t['speciesCode'] in gb or t['speciesCode'] in used]
    rows.sort(key=lambda t: t['o'])
    old = {t['c'] for t in load('taxonomy.json')}
    new = {t['c'] for t in rows}
    print(f'  {len(rows)} taxa ({len(new - old)} added, {len(old - new)} dropped)')
    gone = used & (old - new)
    if gone:
        print('  Note: these codes are no longer in eBird\'s taxonomy:', ', '.join(sorted(gone)))
    save('taxonomy.json', rows)


# ---------------------------------------------------------------- year/life lists
def build_lists(csv_path, year):
    print('Fetching eBird taxonomy to match species names...')
    full = ebird('/ref/taxonomy/ebird?fmt=json')
    by_sci = {}
    for t in full:
        by_sci.setdefault(t['sciName'].lower(), t)
    by_code = {t['speciesCode']: t for t in full}

    def species_code(sci):
        t = by_sci.get(sci.lower())
        if not t:  # subspecies written as three words: try the species
            t = by_sci.get(' '.join(sci.lower().split()[:2]))
        if not t:
            return None
        if t['category'] == 'species':
            return t['speciesCode']
        if t['category'] in ('issf', 'form') and t.get('reportAs') in by_code:
            return t['reportAs']
        return None  # sp., slashes, hybrids and domestics do not count

    life, yr, unknown, rows = set(), set(), set(), 0
    with open(Path(csv_path).expanduser(), newline='', encoding='utf-8-sig') as f:
        for row in csv.DictReader(f):
            if not (row.get('State/Province') or '').startswith('GB-'):
                continue
            rows += 1
            code = species_code(row.get('Scientific Name') or '')
            if not code:
                if not re.search(r' sp\.|/| x |Domestic', row.get('Common Name') or ''):
                    unknown.add(row.get('Common Name'))
                continue
            life.add(code)
            if (row.get('Date') or '').startswith(str(year)):
                yr.add(code)
    if not rows:
        sys.exit('No UK sightings found. Is this the MyEBirdData.csv file from eBird?')
    today = dt.date.today().isoformat()
    print(f'  {rows} UK sightings: {len(life)} species on the UK life list, {len(yr)} in {year}')
    if unknown:
        print('  Not matched (check these):', ', '.join(sorted(unknown)))
    save('yearlist.json', {'asOf': today, 'year': year, 'codes': sorted(yr)})
    save('lifelist.json', {'asOf': today, 'codes': sorted(life)})


# ---------------------------------------------------------------- BirdGuides
class Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.parent, self.kids = tag, dict(attrs), parent, []

    def classes(self):
        return (self.attrs.get('class') or '').split()

    def walk(self):
        for k in self.kids:
            if isinstance(k, Node):
                yield k
                yield from k.walk()

    def text(self):
        return ''.join(k if isinstance(k, str) else k.text() for k in self.kids)

    def find(self, pred):
        return next((n for n in self.walk() if pred(n)), None)


VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}


class Tree(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = Node('#root', [])

    def handle_starttag(self, tag, attrs):
        n = Node(tag, attrs, self.cur)
        self.cur.kids.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_endtag(self, tag):
        n = self.cur
        while n.parent and n.tag != tag:
            n = n.parent
        if n.parent:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.kids.append(data)


def ws(s):
    return re.sub(r'\s+', ' ', s)


def parse_bg_page(text):
    """Same rules as the bgx bookmarklet in help.html."""
    t = Tree()
    t.feed(text)
    out = []
    for d in t.root.walk():
        if d.tag != 'div' or 'sighting' not in d.classes():
            continue
        a = d.find(lambda n: n.tag == 'a' and '/sightings/' in (n.attrs.get('href') or ''))
        m = re.search(r'/sightings/([^/]+)/(\d+)', (a.attrs.get('href') or '') if a else '')
        if not m:
            continue
        hd = d.find(lambda n: 'sighting-header' in n.classes()) or d
        site = sp = None
        for x in (n for n in hd.walk() if n.tag == 'a'):
            h = x.attrs.get('href') or ''
            if re.search(r'/sites/site/', h):
                site = site or x
            elif re.search(r'species-guide|/sightings/', h) and x.text().strip():
                sp = sp or x
        txt = ws(hd.text())
        tm = re.search(r'(\d\d:\d\d)\s*(\d\d/\d\d)', txt)
        rest = txt.replace(tm.group(0), '', 1) if tm else txt
        ob = re.search(r'(\d\d:\d\d)(?!\s*\d\d/)', rest)
        fl = re.search(r'Mega|Negative News|Unconfirmed|Correction|Reported', txt)
        bd = d.find(lambda n: 'sighting-body' in n.classes())
        notes = ws(bd.text().replace('View Sighting', '')).strip() if bd else ''
        if not tm:
            continue
        out.append({'id': m.group(2), 'g': m.group(1), 't': f'{tm.group(1)} {tm.group(2)}',
                    'sp': sp.text().strip() if sp else '', 'si': site.text().strip() if site else '',
                    'o': ob.group(1) if ob else '', 'n': notes, 'f': fl.group(0) if fl else ''})
    return out


SCIFIX = {'hydrobates leucorhoa': 'hydrobates leucorhous'}
SPFIX = {'large shearwater sp': 'lrgshe1', 'large auk sp': 'alcid1',
         'barolo-type shearwater': 'barshe2', 'subalpine warbler sp': 'subwar1'}


def build_birdguides(paths):
    tax = load('taxonomy.json')
    by_code = {t['c']: t for t in tax}
    by_sci = {t['s'].lower(): t for t in tax}
    regions = load('regions.json')
    raw = []
    for p in paths:
        p = Path(p).expanduser()
        s = p.read_text(encoding='utf-8', errors='replace')
        if s.lstrip().startswith('{'):  # bgx payload saved as JSON
            recs = json.loads(s).get('records', [])
        else:
            recs = parse_bg_page(s)
        print(f'  {p.name}: {len(recs)} reports')
        raw += recs
    if not raw:
        sys.exit('No BirdGuides reports found. Save the sightings page with File > Save As > Page Source.')

    today = dt.date.today()

    def when(t):
        tm, dm = t.split(' ')
        dd, mm = dm.split('/')
        y = today.year - (1 if int(mm) > today.month else 0)  # December reports read in January
        return f'{y}-{mm}-{dd}T{tm}'

    def any_site(n):
        for reg in regions:
            if n in (reg.get('bgSites') or {}):
                return reg['bgSites'][n]
        return [None, None]

    unknown_sp, matched_any = set(), set()
    for reg in regions:
        sites = reg.get('bgSites') or {}
        recs = []
        for i, r in enumerate(raw):
            if not reg.get('national') and r['si'] not in sites:
                continue
            if not reg.get('national'):
                matched_any.add(i)
            parts = (r['g'] or '').split('-')
            sci = (parts[0] + ' ' + (parts[1] if len(parts) > 1 else '')).lower()
            t = by_sci.get(SCIFIX.get(sci, sci)) or by_code.get(SPFIX.get((r['sp'] or '').lower()))
            if t:
                code = t['c']
            elif reg.get('national'):
                code = 'x-' + r['g']
            else:
                unknown_sp.add(r['sp'])
                continue
            is_sub = len(parts) > 2 and not re.match(r'^(sp|type)$', parts[2])
            pos = sites[r['si']] if r['si'] in sites else any_site(r['si'])
            recs.append({'id': r['id'], 'key': code + ('|' + r['sp'] if is_sub else ''), 'name': r['sp'],
                         'site': r['si'], 'lat': pos[0], 'lon': pos[1], 'dt': when(r['t']),
                         'obs': r.get('o') or '', 'notes': r.get('n') or '', 'flags': r.get('f') or '',
                         'url': f"https://www.birdguides.com/sightings/{r['g']}/{r['id']}/", 'grade': r.get('r') or ''})
        bg = reg['bg']
        ids = {r['id'] for r in bg['records']}
        added = 0
        for r in recs:
            if r['id'] not in ids:
                ids.add(r['id'])
                bg['records'].append(r)
                added += 1
            if r['flags'] == 'Mega':
                bg['grades'][r['key']] = 'Mega'
            elif r.get('grade') in ('Rare', 'Scarce', 'Local', 'Common'):
                bg['grades'][r['key']] = r['grade']
        newest = max([r['dt'] for r in recs] + [bg['asOf']])
        bg['asOf'] = newest
        cut = (dt.datetime.fromisoformat(newest) - dt.timedelta(days=10)).isoformat(timespec='minutes')
        for r in bg['records']:
            r.pop('grade', None)
        bg['records'] = sorted((r for r in bg['records'] if r['dt'] >= cut), key=lambda r: r['dt'], reverse=True)
        print(f"  {reg['h1']}: {added} new, {len(bg['records'])} in snapshot, up to {newest.replace('T', ' ')}")
    outside = len(raw) - len(matched_any)
    if outside:
        print(f'  {outside} reports were from sites outside the stretches (England & Wales view only)')
    if unknown_sp:
        print('  Species not matched:', ', '.join(sorted(unknown_sp)))
    save('regions.json', regions)


# ---------------------------------------------------------------- check
def check():
    tax = load('taxonomy.json')
    yl, ll = load('yearlist.json'), load('lifelist.json')
    codes = {t['c'] for t in tax}
    print(f'taxonomy.json: {len(tax)} taxa')
    print(f"yearlist.json: {len(yl['codes'])} species in {yl['year']}, as of {yl['asOf']}")
    print(f"lifelist.json: {len(ll['codes'])} species, as of {ll['asOf']}")
    miss = (set(yl['codes']) | set(ll['codes'])) - codes
    if miss:
        print('  codes not in taxonomy.json:', ', '.join(sorted(miss)))
    for reg in load('regions.json'):
        bg = reg['bg']
        print(f"regions.json / {reg['h1']}: {len(bg['records'])} BirdGuides reports, latest {bg['asOf']}, "
              f"{len(reg.get('bgSites') or {})} known sites")


def main(argv):
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == 'taxonomy':
        build_taxonomy()
    elif cmd == 'lists' and rest:
        year = dt.date.today().year
        if '--year' in rest:
            i = rest.index('--year')
            year = int(rest[i + 1])
            rest = rest[:i] + rest[i + 2:]
        build_lists(rest[0], year)
    elif cmd == 'birdguides' and rest:
        build_birdguides(rest)
    elif cmd == 'check':
        check()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == '__main__':
    main(sys.argv[1:])
