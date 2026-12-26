import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desk import location


class LocationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'location.json'

    def test_detect_prefers_first_provider_and_falls_back(self):
        with patch.object(location, 'get', side_effect=[OSError('down'), dict(
                success=True, city='中山', region='广东省', latitude=22.52, longitude=113.38)]) as api:
            found = location.detect()
        self.assertEqual(found['label'], '广东中山')
        self.assertEqual(found['source'], 'ipwho')
        self.assertEqual(found['latitude'], 22.52)
        self.assertEqual(api.call_count, 2)

    def test_detect_none_when_all_fail(self):
        with patch.object(location, 'get', side_effect=OSError('down')):
            self.assertIsNone(location.detect())

    def test_manual_override_persists_and_wins(self):
        place = dict(name='中山', admin1='广东省', latitude=22.52, longitude=113.38)
        with patch.object(location, 'get', return_value=dict(results=[place])) as api:
            data = location.set_manual('中山市', path=self.path)
        self.assertEqual(data['mode'], 'manual')
        self.assertEqual(data['label'], '广东中山')
        self.assertEqual(api.call_args.kwargs['name'], '中山')
        with patch.object(location, 'detect') as detect:
            again = location.current(self.path, now=9999999999)
        detect.assert_not_called()
        self.assertEqual(again['label'], '广东中山')
        self.assertEqual(location.describe(again), '广东中山')

    def test_auto_cache_and_last_known_on_failure(self):
        found = dict(mode='auto', city='中山', label='广东中山', latitude=22.52,
                     longitude=113.38, source='ip-api', updated=0)
        with patch.object(location, 'detect', return_value=dict(found)) as detect:
            first = location.current(self.path, now=1000)
            second = location.current(self.path, now=1000 + 60)
        self.assertEqual(first['label'], '广东中山')
        self.assertEqual(second['label'], '广东中山')
        self.assertEqual(detect.call_count, 1)
        with patch.object(location, 'detect', return_value=None):
            stale = location.current(self.path, now=1000 + location.CACHE_SECONDS + 1)
        self.assertEqual(stale['label'], '广东中山')

    def test_geocode_retries_without_city_suffix(self):
        place = dict(name='中山', admin1='广东省', latitude=22.52, longitude=113.38)
        with patch.object(location, 'get', return_value=dict(results=[place])) as api:
            found = location.geocode('中山市')
        self.assertEqual(found['label'], '广东中山')
        self.assertEqual(api.call_args.kwargs['name'], '中山')
        def lookup(url, **params):
            return dict(results=[place] if params.get('name') == '中山' else [])

        with patch.object(location, 'get', side_effect=lookup) as api:
            self.assertEqual(location.geocode('广东省中山市')['latitude'], 22.52)
        self.assertEqual(api.call_args.kwargs['name'], '中山')
        with patch.object(location, 'get', return_value=dict(results=[])):
            with self.assertRaises(ValueError):
                location.geocode('不存在的地方')


if __name__ == '__main__':
    unittest.main()
