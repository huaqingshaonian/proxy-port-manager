"""节点名称地区识别和代理出口定位。供 app.py 导入，无独立入口。"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import requests

LOOKUP_HOST = 'ipwho.is'
_LOOKUP_URL = f'https://{LOOKUP_HOST}/?fields=success,country_code'

# 国际化数据提供正式名称；这里补充订阅命名中常见的简称、繁体和城市。
_ALIASES = {
    'CN': ('中国大陆', '中国内地', '中國大陸', '中國內地', '大陆', '内地', '深圳', '上海', '北京'),
    'HK': ('中国香港', '中國香港', '香港', '港岛', '港島', 'Hong Kong'),
    'MO': ('中国澳门', '中國澳門', '澳门', '澳門', 'Macau'),
    'TW': ('中国台湾', '中國台灣', '台湾', '台灣', '臺灣', '台湾省', '台北', '臺北', 'Taipei'),
    'JP': ('日本', '东京', '東京', '大阪', 'Tokyo', 'Osaka'),
    'KR': ('韩国', '韓國', '南韩', '南韓', '首尔', '首爾', 'Korea', 'Seoul'),
    'US': ('美国', '美國', '美利坚', '美西', '美东', '美中', 'USA', 'America', 'Los Angeles', 'New York', 'Seattle', 'San Jose'),
    'GB': ('英国', '英國', 'UK', 'Great Britain', 'London', '伦敦', '倫敦'),
    'SG': ('新加坡', '狮城', '獅城', 'Singapore'),
    'MY': ('马来西亚', '大马', '馬來西亞', 'Kuala Lumpur'),
    'TR': ('土耳其', 'Turkey', 'Türkiye', 'Istanbul', '伊斯坦布尔'),
    'AE': ('阿联酋', '阿聯酋', 'Dubai', '迪拜', 'UAE'),
    'VN': ('Vietnam', '越南', '胡志明'),
    'DE': ('德国', '德國', 'Frankfurt', '法兰克福', '法蘭克福'),
    'FR': ('法国', '法國', 'Paris', '巴黎'),
    'NL': ('荷兰', '荷蘭', 'Amsterdam', '阿姆斯特丹'),
    'CA': ('加拿大', 'Toronto', '多伦多', 'Vancouver', '温哥华'),
    'AU': ('澳洲', 'Sydney', '悉尼', '雪梨'),
}
_DISPLAY_OVERRIDES = {'HK': '中国香港', 'MO': '中国澳门', 'TW': '中国台湾'}


class RegionCatalog:
    """读取地区名及旗帜映射。

    assets 为必填 Path，指向含 regions.json、flags 的应用资源目录。
    初始化读取文件，缺失或损坏时让对应的文件或 JSON 异常向上传递。
    """

    def __init__(self, assets: Path):
        data = json.loads((assets / 'regions.json').read_text(encoding='utf-8'))
        self._names = {code: _DISPLAY_OVERRIDES.get(code, names[0]) for code, names in data.items()}
        words = {}
        for code, names in data.items():
            for name in names + list(_ALIASES.get(code, ())):
                if name:
                    words[unicodedata.normalize('NFKC', name).casefold()] = code
        self._words = words
        self._flags = assets / 'flags'
        # 限制英文词边界，但允许 Japan01 和 JP01。短地区代码单独要求大写，避免普通英文误判。
        patterns = []
        for word in sorted(words, key=len, reverse=True):
            escaped = re.escape(word)
            if word[0].isascii() and word[0].isalpha():
                escaped = r'(?<![a-z])' + escaped
            if word[-1].isascii() and word[-1].isalpha():
                escaped += r'(?![a-z])'
            patterns.append(escaped)
        self._full_name = re.compile('|'.join(patterns), flags=re.I)

    def name(self, code: str) -> str | None:
        """返回必填两位大写地区代码对应的中文名，未知代码返回 None，无副作用。"""
        return self._names.get(code)

    def flag_path(self, code: str) -> Path | None:
        """返回必填两位大写地区代码对应的本地 SVG 路径，未知代码返回 None，无副作用。"""
        return self._flags / (code.lower() + '.svg') if code in self._names else None

    @lru_cache(maxsize=2048)
    def from_name(self, name: str) -> str | None:
        """从必填节点名称字符串识别地区代码，无法确认时返回 None，不改原名、不请求网络。"""
        normalized = unicodedata.normalize('NFKC', name)
        for a, b in re.findall(r'([\U0001f1e6-\U0001f1ff])([\U0001f1e6-\U0001f1ff])', normalized):
            code = ''.join(chr(ord(c) - 0x1F1E6 + 65) for c in (a, b))
            if code in self._names:
                return code
        match = self._full_name.search(normalized)
        if match:
            return self._words[match.group().casefold()]
        for code in re.findall(r'(?<![A-Za-z0-9])([A-Z]{2})(?![A-Za-z])', normalized):
            if code == 'UK':
                return 'GB'
            if code in self._names:
                return code
        return None


def lookup_exit_region(proxy_url: str) -> str | None:
    """经必填本地 HTTP 代理 URL 识别其出口地区，返回大写地区代码或 None。

    proxy_url 含必填本地地址和端口（1～65535），可含 URL 编码的认证信息。
    本函数仅请求固定 HTTPS 服务 ipwho.is，连接和读取分别限时 3 秒。
    HTTP、TLS、超时或解析失败均返回 None，不跟随跳转、不直连重试、不写文件。
    """
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(
                _LOOKUP_URL, proxies={'https': proxy_url}, timeout=(3, 3),
                allow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    return None
                payload = response.json()
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get('success') is not True:
        return None
    code = payload.get('country_code')
    return code if isinstance(code, str) and re.fullmatch(r'[A-Z]{2}', code) else None
