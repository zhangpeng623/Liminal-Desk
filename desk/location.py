"""Approximate location: automatic IP geolocation with persisted manual override."""
import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEFAULT_PATH = Path('/root/.config/liminal-desk/location.json')
GEO = 'https://geocoding-api.open-meteo.com/v1/search'
CACHE_SECONDS = 24 * 3600
AUTO_WORDS = ('当前位置', '当地', '自动', '本地', '这里', '当前城市')


def get(url, **params):
    request = Request(url + ('?' + urlencode(params) if params else ''),
                      headers={'User-Agent': 'LiminalDesk/0.2'})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=2.5) as response:
                return json.loads(response.read(65536))
        except OSError:
            if attempt:
                raise


def label_of(region, city):
    region = (region or '').strip().rstrip('省市')
    city = (city or '').strip().rstrip('市')
    if region and city and city not in region:
        return region + city
    return region or city


def place_candidates(name):
    seen = []

    def add(value):
        value = value.strip()
        if value and value not in seen and len(value) <= 35:
            seen.append(value)

    def strip_end(value):
        for suffix in ('市', '区', '县'):
            if value.endswith(suffix) and len(value) > 2:
                return value[:-1]
        return None

    stripped = strip_end(name)
    if stripped:
        add(stripped)
    add(name)
    if '省' in name:
        rest = name.split('省', 1)[1]
        rest_stripped = strip_end(rest)
        if rest_stripped:
            add(rest_stripped)
        add(rest)
    if name.endswith(('区', '县')) and '市' in name:
        add(name.split('市', 1)[0])
    return seen


def geocode(name):
    if not isinstance(name, str):
        raise ValueError('请告诉我城市或区县名')
    name = name.strip()
    if not 1 <= len(name) <= 35:
        raise ValueError('请用简短的城市或区县名')
    for candidate in place_candidates(name):
        try:
            data = get(GEO, name=candidate, count=1, language='zh')
        except (OSError, ValueError):
            continue
        results = data.get('results') if isinstance(data, dict) else None
        if results:
            place = results[0]
            return dict(label=label_of(place.get('admin1'), place.get('name')),
                        city=place.get('name', candidate),
                        latitude=float(place['latitude']),
                        longitude=float(place['longitude']))
    raise ValueError('找不到这个位置，请说得更具体一些')


def detect():
    providers = [
        ('ip-api', 'https://ip-api.com/json/', dict(fields='status,city,regionName,country,lat,lon', lang='zh-CN')),
        ('ipwho', 'https://ipwho.is/', dict(lang='zh-CN')),
        ('ipinfo', 'https://ipinfo.io/json', {}),
    ]
    for source, url, params in providers:
        try:
            data = get(url, **params)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if source == 'ip-api':
            if data.get('status') != 'success':
                continue
            city, region = data.get('city'), data.get('regionName')
            latitude, longitude = data.get('lat'), data.get('lon')
        elif source == 'ipwho':
            if not data.get('success'):
                continue
            city, region = data.get('city'), data.get('region')
            latitude, longitude = data.get('latitude'), data.get('longitude')
        else:
            city, region = data.get('city'), data.get('region')
            loc = str(data.get('loc', '')).split(',')
            latitude = loc[0] if len(loc) == 2 else None
            longitude = loc[1] if len(loc) == 2 else None
        try:
            latitude, longitude = float(latitude), float(longitude)
        except (TypeError, ValueError):
            continue
        label = label_of(region, city)
        if not label:
            continue
        return dict(mode='auto', city=city or '', label=label, latitude=latitude,
                    longitude=longitude, source=source, updated=time.time())
    return None


def load(path=DEFAULT_PATH):
    try:
        data = json.loads(Path(path).read_text('utf8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('mode') not in ('auto', 'manual'):
        return None
    try:
        data['latitude'], data['longitude'] = float(data['latitude']), float(data['longitude'])
    except (KeyError, TypeError, ValueError):
        return None
    if not data.get('label'):
        return None
    return data


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix('.tmp')
    with os.fdopen(os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf8') as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(temporary, path)


def current(path=DEFAULT_PATH, now=None, detect_fn=None):
    now = time.time() if now is None else now
    data = load(path)
    if data and data.get('mode') == 'manual':
        return data
    if data and now - float(data.get('updated') or 0) < CACHE_SECONDS:
        return data
    try:
        found = (detect_fn or detect)()
    except Exception:
        found = None
    if found:
        found['updated'] = now
        save(path, found)
        return found
    return data


def set_manual(place, path=DEFAULT_PATH):
    if isinstance(place, str) and place.strip() in AUTO_WORDS:
        data = current(path)
        return data if data else None
    found = geocode(place)
    data = dict(mode='manual', city=found['city'], label=found['label'],
                latitude=found['latitude'], longitude=found['longitude'],
                source='manual', updated=time.time())
    save(path, data)
    return data


def describe(data):
    if not data:
        return '未定位'
    return data.get('label') or data.get('city') or '未定位'
