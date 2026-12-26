import unittest

from desk.china_cities import resolve


class ChinaCitiesTest(unittest.TestCase):
    def test_changsha_and_province(self):
        for name in ('长沙', '长沙市', '湖南长沙', '湖南省长沙市'):
            info = resolve(name)
            self.assertIsNotNone(info, name)
            self.assertEqual(info['code'], '101250101', name)
            self.assertEqual(info['label'], '湖南长沙', name)

    def test_districts_and_municipalities(self):
        self.assertEqual(resolve('浏阳')['code'], '101250103')
        self.assertEqual(resolve('湖南浏阳')['code'], '101250103')
        self.assertEqual(resolve('北京')['code'], '101010100')
        self.assertEqual(resolve('北京市')['code'], '101010100')
        self.assertEqual(resolve('北京朝阳')['code'], '101010300')
        self.assertEqual(resolve('广东中山')['code'], '101281701')
        self.assertEqual(resolve('中山市')['code'], '101281701')
        self.assertEqual(resolve('广州')['code'], '101280101')

    def test_unknown(self):
        self.assertIsNone(resolve('不存在的地方'))
        self.assertIsNone(resolve(''))
        self.assertIsNone(resolve(None))


if __name__ == '__main__':
    unittest.main()
