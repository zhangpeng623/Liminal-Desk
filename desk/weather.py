"""Weather for the current or requested place. Keeps only a short-lived forecast in RAM."""
import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from china_cities import resolve as resolve_china
    from location import current as current_location, geocode, describe as describe_location
except ImportError:
    from .china_cities import resolve as resolve_china
    from .location import current as current_location, geocode, describe as describe_location

CACHE = {}
CACHE_SECONDS = 300
RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
GEO = 'https://geocoding-api.open-meteo.com/v1/search'
FORECAST = 'https://api.open-meteo.com/v1/forecast'
WEATHER_INDEX = 'https://d1.weather.com.cn/weather_index/'
WEATHER_SK = 'https://d1.weather.com.cn/sk_2d/'
WEATHER_HEADERS = {'User-Agent': 'Mozilla/5.0 (LiminalDesk)',
                   'Referer': 'https://www.weather.com.cn/'}
TZ = timezone(timedelta(hours=8))
CN_SKY = {
    0: '晴', 1: '多云', 2: '阴', 3: '阵雨', 4: '雷阵雨', 5: '雷阵雨伴有冰雹',
    6: '雨夹雪', 7: '小雨', 8: '中雨', 9: '大雨', 10: '暴雨', 11: '大暴雨',
    12: '特大暴雨', 13: '阵雪', 14: '小雪', 15: '中雪', 16: '大雪', 17: '暴雪',
    18: '雾', 19: '冻雨', 20: '沙尘暴', 21: '小到中雨', 22: '中到大雨',
    23: '大到暴雨', 24: '暴雨到大暴雨', 25: '大暴雨到特大暴雨', 26: '小到中雪',
    27: '中到大雪', 28: '大到暴雪', 29: '浮尘', 30: '扬沙', 31: '强沙尘暴',
    53: '霾',
}


def get(url, timeout=2.5, **params):
    req = Request(url + ('?' + urlencode(params) if params else ''),
                  headers={'User-Agent': 'LiminalDesk/0.2'})
    for attempt in range(2):
        try:
            with urlopen(req, timeout=timeout) as response:
                return json.loads(response.read(65536))
        except OSError:
            if attempt:
                raise


def get_text(url, timeout=4, headers=None):
    req = Request(url, headers=headers or WEATHER_HEADERS)
    for attempt in range(2):
        try:
            with urlopen(req, timeout=timeout) as response:
                return response.read(131072).decode('utf8', 'replace')
        except OSError:
            if attempt:
                raise


def js_vars(text):
    """Extract the JSON objects assigned to JavaScript variables."""
    result = {}
    decoder = json.JSONDecoder()
    matches = list(re.finditer(r'var\s+([A-Za-z_$][\w$]*)\s*=', text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        value = text[match.end():end].strip()
        if value.endswith(';'):
            value = value[:-1].strip()
        try:
            result[match.group(1)], _ = decoder.raw_decode(value)
        except ValueError:
            continue
    return result


def cn_condition(code):
    try:
        return CN_SKY.get(int(str(code).strip()), '')
    except (TypeError, ValueError):
        return ''


def day_type(item):
    day = cn_condition(item.get('fa'))
    night = cn_condition(item.get('fb'))
    if day and night and day != night:
        return day + '转' + night
    return day or night


def aqi_level(value):
    try:
        aqi = int(float(value))
    except (TypeError, ValueError):
        return ''
    if aqi <= 50:
        return '优'
    if aqi <= 100:
        return '良'
    if aqi <= 150:
        return '轻度污染'
    if aqi <= 200:
        return '中度污染'
    if aqi <= 300:
        return '重度污染'
    return '严重污染'


def condition(code):
    for codes, text in [((0,), '晴'), ((1, 2), '晴间多云'), ((3,), '阴'), ((45, 48), '雾'),
                        ((51, 53, 55), '毛毛雨'), ((56, 57, 66, 67), '冻雨'), ((61,), '小雨'),
                        ((63,), '中雨'), ((65,), '大雨'), ((71, 73, 75, 77, 85, 86), '雪'),
                        ((80, 81, 82), '阵雨'), ((95, 96, 99), '雷雨')]:
        if code in codes:
            return text
    return '天气现象未知'


def next_hours(hourly, current_time, count=6):
    times = hourly.get('time') or []
    start = 0
    for index, value in enumerate(times):
        if value >= current_time:
            start = index
            break
    else:
        start = 0
    end = start + count
    return dict(
        precipitation_probability=[0 if v is None else v
                                   for v in (hourly.get('precipitation_probability') or [])[start:end]],
        weather_code=[0 if v is None else v for v in (hourly.get('weather_code') or [])[start:end]],
    )


def summarize(label, lat, lon, data):
    cur, days = data['current'], data['daily']
    current_time = str(cur.get('time', ''))
    hourly = next_hours(data.get('hourly') or {}, current_time)
    rain_now = any(code in RAIN_CODES for code in hourly['weather_code'])
    rain_prob = max(hourly['precipitation_probability'] or [0])
    rain = rain_now or rain_prob >= 50
    min_today, max_today = days['temperature_2m_min'][0], days['temperature_2m_max'][0]
    min_tomorrow = days['temperature_2m_min'][1] if len(days['temperature_2m_min']) > 1 else min_today
    cold = min_today <= 12 or min_tomorrow <= 12 or (max_today - min_today) >= 8
    lines = ['天气地点' + label,
             current_time.replace('T', ' ') + ' 当前估计气温' + str(cur['temperature_2m']) + '℃，' + condition(cur['weather_code'])]
    for index, day in enumerate(['今天', '明天']):
        lines.append(f"{day}{condition(days['weather_code'][index])} {days['temperature_2m_min'][index]}到"
                     f"{days['temperature_2m_max'][index]}℃，降水概率{days['precipitation_probability_max'][index]}%")
    if rain:
        lines.append('未来几小时可能下雨，出门记得带伞')
    if cold:
        lines.append('今天偏冷或温差较大，注意添衣')
    return dict(message='，'.join(lines), source='Open-Meteo', city=label, label=label,
                latitude=lat, longitude=lon, rain=rain, cold=cold,
                rain_text='今天有雨，出门记得带伞', cold_text='天气偏冷，注意添衣',
                min=min_today, max=max_today, rain_prob=days['precipitation_probability_max'][0],
                current_temp=cur['temperature_2m'], obs_time=current_time, updated=time.time())


def backup(label, lat, lon, city):
    d = get(f'https://wttr.in/{lat:.2f},{lon:.2f}', format='j1')
    cur = d['current_condition'][0]
    code = int(cur['weatherCode'])
    sky = ('晴' if code == 113 else '多云' if code in (116, 119) else '阴' if code == 122
           else '雾' if code in (143, 248, 260) else '有雨' if code in
           (176, 263, 266, 293, 296, 299, 302, 305, 308, 353, 356, 359) else '')
    lines = ['天气地点' + label,
             cur.get('localObsDateTime', d['weather'][0]['date']) + ' 当前气温' + str(int(cur['temp_C'])) + '℃，' + sky]
    rain = code in (176, 263, 266, 293, 296, 299, 302, 305, 308, 353, 356, 359)
    cold = int(cur['temp_C']) <= 12
    for index, day in enumerate(d['weather'][:2]):
        chance = max(int(h['chanceofrain']) for h in day['hourly'])
        if index == 0:
            rain = rain or chance >= 50
        cold = cold or int(day['mintempC']) <= 12 or int(day['maxtempC']) - int(day['mintempC']) >= 8
        lines.append(f"{day['date']} {int(day['mintempC'])}到{int(day['maxtempC'])}℃，最高降雨概率{chance}%")
    return dict(message='，'.join(lines), source='wttr.in', city=label, label=label,
                latitude=lat, longitude=lon, rain=rain, cold=cold,
                rain_text='今天有雨，出门记得带伞', cold_text='天气偏冷，注意添衣',
                min=int(d['weather'][0]['mintempC']), max=int(d['weather'][0]['maxtempC']),
                current_temp=int(cur['temp_C']))


def observation_time(record, now):
    clock = datetime.strptime(record['time'], '%H:%M')
    observed = now.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
    if observed > now + timedelta(minutes=5):
        observed -= timedelta(days=1)
    if record.get('date'):
        date = re.match(r'(\d+)月(\d+)日', record['date'])
        if not date or tuple(map(int, date.groups())) != (observed.month, observed.day):
            raise ValueError('wrong observation date')
    if now - observed > timedelta(minutes=90):
        raise ValueError('stale observation')
    return observed


def china_weather(info):
    code = info['code']
    data = js_vars(get_text(WEATHER_INDEX + code + '.html'))
    forecast = ((data.get('fc') or {}).get('f') or [])
    if not forecast:
        raise ValueError('china weather empty')
    city_info = (data.get('cityDZ') or {}).get('weatherinfo') or {}
    now = datetime.now(TZ)
    observations = [data.get('dataSK')]
    try:
        observations.append(js_vars(get_text(WEATHER_SK + code + '.html', timeout=3)).get('dataSK'))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    today_date = str(forecast[0].get('fi') or '')
    if tuple(map(int, today_date.split('/'))) != (now.month, now.day):
        raise ValueError('china weather stale')
    valid = []
    for record in observations:
        if not isinstance(record, dict) or str(record.get('city', code)) != code:
            continue
        try:
            temp = float(record['temp'])
            if math.isfinite(temp) and -90 <= temp <= 60:
                valid.append((observation_time(record, now), temp, record))
        except (KeyError, TypeError, ValueError):
            continue
    if not valid:
        raise ValueError('china weather missing recent observation')
    observed, current_temp, sk = max(valid, key=lambda entry: entry[0])

    def day(index):
        item = forecast[index] if index < len(forecast) else forecast[-1]
        try:
            high = int(round(float(item.get('fc'))))
            low = int(round(float(item.get('fd'))))
        except (TypeError, ValueError):
            raise ValueError('china weather temperature')
        return dict(high=high, low=low,
                    type=day_type(item) or str(city_info.get('weather') or ''))

    today, tomorrow = day(0), day(1) if len(forecast) > 1 else day(0)
    label = info.get('label') or city_info.get('city') or ''
    if abs(current_temp - round(current_temp)) < 0.05:
        temp_text = '%d' % round(current_temp)
    else:
        temp_text = '%.1f' % current_temp
    sky = str(sk.get('weather') or city_info.get('weather') or today['type'])
    wind = str(sk.get('WD') or city_info.get('wd') or '') + str(sk.get('WS') or city_info.get('ws') or '')
    quality = aqi_level(sk.get('aqi'))
    alarms = (data.get('alarmDZ') or {}).get('w') or []
    alarm = ''
    if alarms and isinstance(alarms[0], dict):
        alarm = str(alarms[0].get('w5') or '') + str(alarms[0].get('w7') or '')
    rain_today = any(k in today['type'] for k in ('雨', '雪')) or any(k in sky for k in ('雨', '雪'))
    rain_tomorrow = any(k in tomorrow['type'] for k in ('雨', '雪'))
    rain = rain_today or rain_tomorrow
    rain_text = ('今天有雨，出门记得带伞' if rain_today else
                 ('明天有雨，出门记得带伞' if rain_tomorrow else ''))
    cold = (today['low'] <= 12 or tomorrow['low'] <= 12 or
            (today['high'] - today['low']) >= 8)
    current = ['现在%s℃（%s观测）' % (temp_text, observed.strftime('%H:%M'))]
    if sky:
        current.append(sky)
    if wind:
        current.append(wind)
    if quality:
        current.append('空气质量' + quality)
    lines = ['天气地点' + label,
             '，'.join(current),
             '全天预报：今天%d到%d℃，%s' % (today['low'], today['high'], today['type']),
             '明天%d到%d℃，%s' % (tomorrow['low'], tomorrow['high'], tomorrow['type'])]
    if rain:
        lines.append(rain_text)
    if cold:
        lines.append('天气偏冷或温差较大，注意添衣')
    if alarm:
        lines.append('预警：' + alarm)
    return dict(message='，'.join(lines), source='中国天气网', city=label, label=label,
                code=info['code'], rain=rain, cold=cold, rain_text=rain_text,
                cold_text='天气偏冷，注意添衣', min=today['low'], max=today['high'],
                current_temp=current_temp, quality=quality, alarm=alarm,
                obs_time=str(sk.get('time') or ''), fctime=str(city_info.get('fctime') or ''),
                updated=time.time())


def weather(city='', path=None, now=None, detect_fn=None):
    if not isinstance(city, str) or len(city) > 35:
        return dict(error='请指定城市')
    city = city.strip()
    if city in ('当前位置', '当地', '自动', '本地', '这里', '当前城市'):
        city = ''
    now = time.time() if now is None else now
    try:
        if city:
            key = 'city:' + city
            stamp, cached = CACHE.get(key, (-1000, None))
            if cached is not None and now - stamp < CACHE_SECONDS:
                return cached
            info = resolve_china(city)
            if info:
                try:
                    result = china_weather(info)
                    CACHE[key] = (now, result)
                    return result
                except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
                    pass
            place = geocode(city)
            label, lat, lon = place['label'], place['latitude'], place['longitude']
        else:
            place = current_location(path, now, detect_fn) if path is not None else current_location(now=now, detect_fn=detect_fn)
            if not place:
                return dict(error='暂时无法定位，请告诉我你在哪个城市')
            label, lat, lon = describe_location(place), place['latitude'], place['longitude']
            info = resolve_china(label) or resolve_china(place.get('city', ''))
            if info:
                key = 'auto:' + info['code']
                stamp, cached = CACHE.get(key, (-1000, None))
                if cached is not None and now - stamp < CACHE_SECONDS:
                    return cached
                try:
                    result = china_weather(info)
                    CACHE[key] = (now, result)
                    return result
                except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
                    pass
            key = 'auto:%.2f,%.2f' % (lat, lon)
            stamp, cached = CACHE.get(key, (-1000, None))
            if cached is not None and now - stamp < CACHE_SECONDS:
                return cached
        try:
            data = get(FORECAST, latitude=lat, longitude=lon, timezone='auto', forecast_days=2,
                       current='temperature_2m,weather_code',
                       daily='temperature_2m_min,temperature_2m_max,precipitation_probability_max,weather_code',
                       hourly='precipitation_probability,weather_code,temperature_2m')
            result = summarize(label, lat, lon, data)
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            result = backup(label, lat, lon, city)
        CACHE[key] = now, result
        return result
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return dict(error='暂时无法定位或获取天气，请说城市名再试')
