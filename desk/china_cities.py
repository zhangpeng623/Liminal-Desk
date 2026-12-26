"""Resolve Chinese province/city/district names to weather.com.cn city codes."""
import json
from pathlib import Path

DATA_PATH = Path(__file__).with_name('china_cities.json')
_cache = None
MUNICIPALITIES = {'10101', '10102', '10103', '10104'}
SUFFIXES = ('壮族自治区', '回族自治区', '维吾尔自治区', '自治区', '特别行政区', '省', '市')


def load_data():
    global _cache
    if _cache is None:
        _cache = json.loads(DATA_PATH.read_text('utf8'))
    return _cache


def _strip(value):
    value = (value or '').strip().replace(' ', '')
    changed = True
    while changed:
        changed = False
        for suffix in SUFFIXES:
            if value.endswith(suffix) and len(value) > len(suffix):
                value = value[:-len(suffix)]
                changed = True
                break
    return value


def resolve(name):
    """Return {code, label, province, city, station} or None."""
    if not isinstance(name, str):
        return None
    raw = name.strip().replace(' ', '')
    if not raw or len(raw) > 35:
        return None
    data = load_data()
    provinces = data['provinces']
    cities = data['cities']
    stations = data['stations']
    province_code = None
    province_name = ''
    rest = raw
    for code, pname in sorted(provinces.items(), key=lambda item: -len(item[1])):
        if pname and pname in raw:
            province_code, province_name = code, pname
            rest = raw.replace(pname, '', 1)
            break
    rest_clean = _strip(rest)
    if province_code:
        if province_code in MUNICIPALITIES:
            city_code = province_code + '00'
            station_map = stations.get(city_code, {})
            station_key, station_name = None, ''
            target = rest_clean
            if target:
                for key, value in station_map.items():
                    if _strip(value) == target or value in rest_clean:
                        station_key, station_name = key, value
                        break
            if station_key is None:
                station_key = '01' if '01' in station_map else next(iter(station_map), '01')
                station_name = station_map.get(station_key, province_name)
            code = province_code + station_key + '00'
            label = province_name + (station_name if station_name != province_name else '')
            return dict(code=code, label=label, province=province_name,
                        city=province_name, station=station_name)
        city_map = cities.get(province_code, {})
        city_key, city_name = None, ''
        if rest_clean:
            for key, value in city_map.items():
                if _strip(value) == rest_clean or _strip(value) in rest_clean or rest_clean.startswith(_strip(value)):
                    city_key, city_name = key, value
                    break
        if city_key is None and len(city_map) == 1:
            city_key, city_name = next(iter(city_map.items()))
        if city_key is not None:
            city_code = province_code + city_key
            station_map = stations.get(city_code, {})
            station_key, station_name = None, ''
            target = rest_clean[len(city_name):] if rest_clean.startswith(city_name) else ''
            for key, value in station_map.items():
                clean = _strip(value)
                if target and (clean == target or target.startswith(clean) or clean in target):
                    station_key, station_name = key, value
                    break
            if station_key is None:
                for key, value in station_map.items():
                    if _strip(value) == _strip(city_name):
                        station_key, station_name = key, value
                        break
            if station_key is None:
                station_key = next(iter(station_map), None)
                station_name = station_map.get(station_key, city_name)
            if station_key is not None:
                code = city_code + station_key
                label = province_name + (city_name if station_name == city_name else city_name + station_name)
                return dict(code=code, label=label, province=province_name,
                            city=city_name, station=station_name)
        # province given but city not matched: search stations in the province.
        for city_code, station_map in stations.items():
            if not city_code.startswith(province_code):
                continue
            for key, value in station_map.items():
                if rest_clean and (_strip(value) == rest_clean or _strip(value) in rest_clean):
                    parent = city_map.get(city_code[len(province_code):], '')
                    code = city_code + key
                    label = province_name + (parent or value)
                    return dict(code=code, label=label, province=province_name,
                                city=parent or value, station=value)
        return None
    target = _strip(raw)
    if not target:
        return None
    matches = []
    for pcode, city_map in cities.items():
        for ckey, cname in city_map.items():
            if _strip(cname) == target:
                matches.append((pcode, ckey, cname))
    if matches:
        pcode, ckey, cname = matches[0]
        province_name = provinces.get(pcode, '')
        city_code = pcode + ckey
        station_map = stations.get(city_code, {})
        station_key = None
        for key, value in station_map.items():
            if _strip(value) == _strip(cname):
                station_key = key
                break
        if station_key is None:
            station_key = '01' if '01' in station_map else next(iter(station_map), '01')
        station_name = station_map.get(station_key, cname)
        if pcode in MUNICIPALITIES:
            code = pcode + station_key + '00'
            label = province_name + (station_name if station_name != province_name else '')
        else:
            code = city_code + station_key
            label = province_name + cname
        return dict(code=code, label=label, province=province_name, city=cname, station=station_name)
    for pcode, city_map in cities.items():
        province_name = provinces.get(pcode, '')
        for ckey, cname in city_map.items():
            city_code = pcode + ckey
            for skey, sname in stations.get(city_code, {}).items():
                if _strip(sname) == target:
                    code = (pcode + skey + '00') if pcode in MUNICIPALITIES else (city_code + skey)
                    label = province_name + (sname if pcode in MUNICIPALITIES else cname + (sname if sname != cname else ''))
                    return dict(code=code, label=label, province=province_name,
                                city=cname, station=sname)
    return None
