#!/usr/bin/env python3
r"""机场订阅解析与文件导出。Python 3.10+，YAML 订阅需要安装 PyYAML。

推荐的函数调用方式（调用方与本文件在同一目录时可直接 import）：

    from subscription_parser import parse_subscription_url

    result = parse_subscription_url(
        subscription_url="https://your-provider.example/sub?token=你的令牌",
        output_format="jsonl",               # 支持 jsonl / json / sqlite / mihomo
        output_file="D:/proxy-data/nodes.jsonl",  # 指定最终输出文件
        exclude_regions="香港",             # 排除香港；也可传 ["HK", "日本"]
    )
    print("导出节点数：", result["node_count"])
    print("文件位置：", result["output_file"])

多个订阅合并时，可只传 subscription_urls=["订阅链接1", "订阅链接2"]，
也可以保留 subscription_url，再通过 subscription_urls 添加其他机场。
所有来源共用去重、地区过滤和端口分配，最终写入同一个 output_file。

在项目根目录运行（Windows PowerShell）：
    .venv\Scripts\python.exe subscription_parser.py --help
    .venv\Scripts\python.exe subscription_parser.py --sources-file subscriptions.txt --output nodes.jsonl
subscriptions.txt 需自行准备，每行一个订阅 URL 或本地节点文件路径。
成功后覆盖工作目录中的 nodes.jsonl 和 import_report.json，不启动 Mihomo。
无参数仅显示帮助，不访问网络或写文件。其他参数和默认值见 --help。
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class SubscriptionError(ValueError):
    pass


def b64decode(value: str) -> str:
    value = re.sub(r"\s+", "", urllib.parse.unquote(value)).rstrip("=")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True).decode("utf-8-sig")
    except (ValueError, UnicodeError) as exc:
        raise SubscriptionError("无效的 UTF-8 Base64 内容") from exc


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if str(value).lower() in {"1", "true", "yes"}:
        return True
    if str(value).lower() in {"0", "false", "no", "", "none"}:
        return False
    raise SubscriptionError("无效的布尔参数")


def valid_port(value) -> int:
    try:
        port = int(value)
    except (ValueError, TypeError) as exc:
        raise SubscriptionError("节点缺少有效端口") from exc
    if isinstance(value, bool) or str(port) != str(value) or not 1 <= port <= 65535:
        raise SubscriptionError("端口必须为 1~65535 的整数")
    return port


# 位置只取节点标签，不把中转服务器 IP 的位置当作出口位置。
COUNTRIES = {
    "HK": ("香港", ["香港", "Hong Kong", "HongKong", "HK", "港"]),
    "TW": ("台湾", ["台湾", "臺灣", "Taiwan", "TW", "台北", "臺北"]),
    "MO": ("澳门", ["澳门", "澳門", "Macau", "Macao", "MO"]),
    "JP": ("日本", ["日本", "Japan", "JP", "东京", "東京", "大阪"]),
    "SG": ("新加坡", ["新加坡", "Singapore", "SG", "狮城", "獅城"]),
    "US": ("美国", ["美国", "美國", "United States", "USA", "US", "洛杉矶", "硅谷"]),
    "GB": ("英国", ["英国", "英國", "United Kingdom", "Britain", "UK", "GB", "伦敦"]),
    "DE": ("德国", ["德国", "德國", "Germany", "DE", "法兰克福"]),
    "FR": ("法国", ["法国", "法國", "France", "FR", "巴黎"]),
    "KR": ("韩国", ["韩国", "韓國", "South Korea", "Korea", "KR", "首尔", "首爾"]),
    "CA": ("加拿大", ["加拿大", "Canada", "CA", "多伦多", "温哥华"]),
    "AU": ("澳大利亚", ["澳大利亚", "Australia", "AU", "悉尼", "墨尔本"]),
    "RU": ("俄罗斯", ["俄罗斯", "Russia", "RU", "莫斯科"]),
    "IN": ("印度", ["印度", "India", "IN", "孟买"]),
    "NL": ("荷兰", ["荷兰", "Netherlands", "NL", "阿姆斯特丹"]),
    "TR": ("土耳其", ["土耳其", "Turkey", "Türkiye", "TR"]),
    "TH": ("泰国", ["泰国", "Thailand", "TH", "曼谷"]),
    "VN": ("越南", ["越南", "Vietnam", "VN", "胡志明"]),
    "MY": ("马来西亚", ["马来西亚", "Malaysia", "MY", "吉隆坡"]),
    "PH": ("菲律宾", ["菲律宾", "Philippines", "PH", "马尼拉"]),
    "ID": ("印度尼西亚", ["印度尼西亚", "Indonesia", "ID", "雅加达"]),
    "BR": ("巴西", ["巴西", "Brazil", "BR", "圣保罗"]),
    "AR": ("阿根廷", ["阿根廷", "Argentina", "AR"]),
    "CH": ("瑞士", ["瑞士", "Switzerland", "CH", "苏黎世"]),
    "SE": ("瑞典", ["瑞典", "Sweden", "SE", "斯德哥尔摩"]),
    "FI": ("芬兰", ["芬兰", "Finland", "FI", "赫尔辛基"]),
    "NO": ("挪威", ["挪威", "Norway", "NO"]),
    "IT": ("意大利", ["意大利", "Italy", "IT", "米兰"]),
    "ES": ("西班牙", ["西班牙", "Spain", "ES", "马德里"]),
    "PL": ("波兰", ["波兰", "Poland", "PL"]),
    "IE": ("爱尔兰", ["爱尔兰", "Ireland", "IE"]),
    "NZ": ("新西兰", ["新西兰", "New Zealand", "NZ"]),
    "AE": ("阿联酋", ["阿联酋", "UAE", "AE", "迪拜"]),
    "ZA": ("南非", ["南非", "South Africa", "ZA"]),
    "CN": ("中国大陆", ["中国", "China", "CN", "北京", "上海", "广州", "深圳"]),
}
CITIES = {
    "香港": ("HK", ["香港", "Hong Kong"]), "台北": ("TW", ["台北", "臺北", "Taipei"]),
    "东京": ("JP", ["东京", "東京", "Tokyo"]), "大阪": ("JP", ["大阪", "Osaka"]),
    "新加坡": ("SG", ["新加坡", "Singapore"]), "洛杉矶": ("US", ["洛杉矶", "Los Angeles"]),
    "圣何塞": ("US", ["圣何塞", "San Jose", "硅谷"]), "纽约": ("US", ["纽约", "New York"]),
    "西雅图": ("US", ["西雅图", "Seattle"]), "伦敦": ("GB", ["伦敦", "London"]),
    "法兰克福": ("DE", ["法兰克福", "Frankfurt"]), "巴黎": ("FR", ["巴黎", "Paris"]),
    "首尔": ("KR", ["首尔", "首爾", "Seoul"]), "悉尼": ("AU", ["悉尼", "Sydney"]),
    "多伦多": ("CA", ["多伦多", "Toronto"]), "温哥华": ("CA", ["温哥华", "Vancouver"]),
    "墨尔本": ("AU", ["墨尔本", "Melbourne"]), "莫斯科": ("RU", ["莫斯科", "Moscow"]),
    "孟买": ("IN", ["孟买", "Mumbai"]), "阿姆斯特丹": ("NL", ["阿姆斯特丹", "Amsterdam"]),
    "曼谷": ("TH", ["曼谷", "Bangkok"]), "胡志明市": ("VN", ["胡志明", "Ho Chi Minh City"]),
    "吉隆坡": ("MY", ["吉隆坡", "Kuala Lumpur"]), "马尼拉": ("PH", ["马尼拉", "Manila"]),
    "雅加达": ("ID", ["雅加达", "Jakarta"]), "圣保罗": ("BR", ["圣保罗", "Sao Paulo", "São Paulo"]),
    "苏黎世": ("CH", ["苏黎世", "Zurich"]), "斯德哥尔摩": ("SE", ["斯德哥尔摩", "Stockholm"]),
    "赫尔辛基": ("FI", ["赫尔辛基", "Helsinki"]), "米兰": ("IT", ["米兰", "Milan"]),
    "马德里": ("ES", ["马德里", "Madrid"]), "迪拜": ("AE", ["迪拜", "Dubai"]),
    "北京": ("CN", ["北京", "Beijing"]), "上海": ("CN", ["上海", "Shanghai"]),
    "广州": ("CN", ["广州", "Guangzhou"]), "深圳": ("CN", ["深圳", "Shenzhen"]),
}


def alias_matches(name: str, alias: str) -> bool:
    if alias.isascii():
        return bool(re.search(r"(?<![a-zA-Z])" + re.escape(alias) + r"(?![a-zA-Z])", name, re.I))
    if len(alias) == 1:
        return bool(re.search(r"(?:^|[\s|_\-])" + alias + r"(?=$|[\d\s|_\-])", name))
    return alias in name


def infer_location(name: str) -> dict:
    flags = re.findall(r"[\U0001F1E6-\U0001F1FF]{2}", name)
    code = None
    evidence = None
    city = None
    # 机场常给台湾节点标 🇨🇳；明确的城市/地区文字比装饰性旗帜更具体。
    for label, (cc, aliases) in CITIES.items():
        if any(alias_matches(name, a) for a in aliases):
            city, code, evidence = label, cc, label
            break
    if code is None:
        for cc, (_, aliases) in COUNTRIES.items():
            matched = next((a for a in aliases if len(a) > 2 and alias_matches(name, a)
                            or (not a.isascii() and len(a) > 1 and alias_matches(name, a))), None)
            if matched:
                code, evidence = cc, matched
                break
    if code is None and flags:
        code = "".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in flags[-1])
        evidence = flags[-1]
    if code is None:
        for cc, (_, aliases) in COUNTRIES.items():
            matched = next((a for a in aliases if alias_matches(name, a)), None)
            if matched:
                code, evidence = cc, matched
                break
    return {"country_code": code, "country": COUNTRIES.get(code, (code or "未知",))[0],
            "city": city, "source": "node_name" if code else "unknown",
            "evidence": evidence, "verified": False}


def _normalize_excluded_regions(exclude_regions: str | list[str] | None) -> set[str]:
    """统一地区名称/代码/旗帜；精确匹配别名，避免 HK 误匹配其他名称的一部分。"""
    if exclude_regions is None:
        return set()
    if isinstance(exclude_regions, str):
        values = [exclude_regions]
    elif isinstance(exclude_regions, list) and all(isinstance(v, str) for v in exclude_regions):
        values = exclude_regions
    else:
        raise SubscriptionError("exclude_regions 必须为字符串、字符串列表或 None")

    def key(value):
        value = unicodedata.normalize("NFKC", value).casefold().strip()
        return re.sub(r"[\s_\-]+", "", value)

    city_aliases = {key(alias): "city:" + city for city, (_, aliases) in CITIES.items()
                    for alias in [city, *aliases]}
    aliases = {}
    for cc, (country, names) in COUNTRIES.items():
        for alias in [cc, country, *names]:
            # 东京/台北等城市只过滤该城市，不把大阪/其他台湾节点一并排除。
            normalized = key(alias)
            aliases[normalized] = city_aliases.get(normalized, cc)
        # 香港、新加坡同时是城市和地区，按地区整体过滤。
        for alias in [cc, country]:
            aliases[key(alias)] = cc
    aliases.update({k: v for k, v in city_aliases.items() if k not in aliases})
    for cc, names in {
        "HK": ["Hong Kong", "HongKong", "Hong Kong SAR", "香港特别行政区", "香港特別行政區", "中国香港", "中國香港"],
        "MO": ["Macau", "Macao", "澳门特别行政区", "澳門特別行政區", "中国澳门", "中國澳門"],
        "SG": ["Singapore"], "TW": ["台灣", "臺灣"],
        "unknown": ["未知", "未知地区", "未知地區", "unknown"],
    }.items():
        for alias in names:
            aliases[key(alias)] = cc

    def resolve(value):
        value = unicodedata.normalize("NFKC", value).strip()
        if re.fullmatch(r"(?:[\U0001F1E6-\U0001F1FF]{2}\s*)+", value):
            return {"".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in flag)
                    for flag in re.findall(r"[\U0001F1E6-\U0001F1FF]{2}", value)}
        # 兼容“🇭🇰香港”“香港节点”；有明确文字时按文字解释旗帜。
        value = re.sub(r"[\U0001F1E6-\U0001F1FF]", "", value).strip()
        value = re.sub(r"(?:节点|節點|地区|地區)$", "", value).strip()
        if key(value) in aliases:
            return {aliases[key(value)]}
        # 整个名称优先，所以 Hong Kong 不会被拆开；HK JP 可以按空白分隔。
        parts = value.split()
        if len(parts) > 1 and all(key(p) in aliases for p in parts):
            return {aliases[key(p)] for p in parts}
        raise SubscriptionError("无法识别 exclude_regions 中的地区，请使用已支持的地区名称、代码、城市名或旗帜")

    excluded = set()
    for value in values:
        for token in re.split(r"[,，;；|、/\r\n]+", unicodedata.normalize("NFKC", value)):
            if token.strip():
                excluded.update(resolve(token))
    return excluded


def _filter_regions(nodes: list[dict], excluded: set[str]) -> tuple[list[dict], int]:
    """根据解析后的 location 过滤；未知位置默认保留，过滤行为不算解析错误。"""
    kept = []
    for node in nodes:
        location = node["location"]
        code, city = location.get("country_code"), location.get("city")
        if code in excluded or (city and "city:" + city in excluded):
            continue
        if not code and "unknown" in excluded:
            continue
        kept.append(node)
    return kept, len(nodes) - len(kept)


def parse_uri(uri: str) -> tuple[dict, dict, str | None]:
    """返回基础节点、原始参数、转换限制。所有未知参数保留，避免静默丢参数。"""
    scheme = uri.split(":", 1)[0].lower()
    if scheme == "vmess":
        payload = uri.split("://", 1)[1].split("#", 1)[0]
        if "@" not in payload:
            raw = json.loads(b64decode(payload))
            if not isinstance(raw, dict):
                raise SubscriptionError("VMess 内容必须是 JSON 对象")
            p = {"type": "vmess", "name": raw.get("ps", ""), "server": raw.get("add"),
                 "port": raw.get("port"), "uuid": raw.get("id"),
                 "alterId": int(raw.get("aid", 0)), "cipher": raw.get("scy", "auto"),
                 "udp": True, "tls": raw.get("tls") in ("tls", "1", True)}
            q = {"type": str(raw.get("net", "tcp")), "path": str(raw.get("path", "")),
                 "host": str(raw.get("host", "")), "sni": str(raw.get("sni", "")),
                 "alpn": str(raw.get("alpn", "")), "fp": str(raw.get("fp", ""))}
            error = apply_transport(p, q)
            allowed = {"v", "ps", "add", "port", "id", "aid", "scy", "net", "type", "host", "path", "tls", "sni", "alpn", "fp"}
            if set(raw) - allowed or raw.get("type", "none") not in ("none", "", None):
                error = "VMess 含暂不转换的参数或 TCP 伪装；原始参数已保留"
            return p, {"uri": uri, "parameters": raw}, error
    if scheme == "ssr":
        decoded = b64decode(uri.split("://", 1)[1].split("#", 1)[0])
        body, _, query = decoded.partition("/?")
        server, port, protocol, cipher, obfs, password = body.rsplit(":", 5)
        q = dict(urllib.parse.parse_qsl(query, keep_blank_values=True))
        params = {k: b64decode(v) for k, v in q.items()}
        p = {"type": "ssr", "server": server.strip("[]"), "port": port, "cipher": cipher,
             "password": b64decode(password), "protocol": protocol, "obfs": obfs,
             "protocol-param": params.get("protoparam", ""), "obfs-param": params.get("obfsparam", ""),
             "name": params.get("remarks", ""), "udp": True}
        error = "SSR 含暂不转换的参数" if set(q) - {"remarks", "group", "protoparam", "obfsparam"} else None
        return p, {"uri": uri, "parameters": params}, error
    if scheme == "ss":
        body, sep, fragment = uri.split("://", 1)[1].partition("#")
        if "@" not in body:
            encoded, mark, query = body.partition("?")
            auth, address = b64decode(encoded).rsplit("@", 1)
            method, password = auth.split(":", 1)
            body = urllib.parse.quote(method, safe="") + ":" + urllib.parse.quote(password, safe="") + "@" + address
            body += "?" + query if mark else ""
        uri_to_parse = "ss://" + body + ("#" + fragment if sep else "")
    else:
        uri_to_parse = uri
    parsed = urllib.parse.urlsplit(uri_to_parse)
    q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    q = dict(q_pairs)
    protocol = {"hy2": "hysteria2", "socks": "socks5", "https": "http"}.get(scheme, scheme)
    if protocol not in {"ss", "vmess", "vless", "trojan", "hysteria", "hysteria2", "tuic", "socks5", "http", "anytls"}:
        raise SubscriptionError("不支持的节点协议")
    defaults = {"trojan": 443, "vless": 443, "hysteria": 443, "hysteria2": 443, "tuic": 443,
                "anytls": 443, "http": 443 if scheme == "https" else 80, "socks5": 1080}
    try:
        server_port = parsed.port
        port_range = None
    except ValueError:
        port_range = parsed.netloc.rsplit("@", 1)[-1].rsplit(":", 1)[-1]
        if protocol not in {"hysteria", "hysteria2"} or not re.fullmatch(r"\d+(?:[-:]\d+)?(?:,\d+(?:[-:]\d+)?)*", port_range):
            raise SubscriptionError("无效的节点端口")
        for segment in port_range.split(","):
            bounds = re.split("[-:]", segment)
            for bound in bounds:
                valid_port(bound)
            if len(bounds) == 2 and int(bounds[0]) > int(bounds[1]):
                raise SubscriptionError("跳跃端口范围顺序无效")
        server_port = int(re.split("[-:,]", port_range)[0])
    p = {"type": protocol, "name": urllib.parse.unquote(parsed.fragment), "server": parsed.hostname,
         "port": server_port if server_port is not None else defaults.get(protocol), "udp": True}
    if port_range:
        p["ports"] = port_range.replace(":", "-")
    userinfo = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else ""
    if protocol == "ss":
        auth = urllib.parse.unquote(userinfo)
        if ":" not in auth:
            auth = b64decode(auth)
        p["cipher"], p["password"] = auth.split(":", 1)
        if q.get("plugin"):
            parts = q["plugin"].split(";")
            p["plugin"] = {"obfs-local": "obfs", "simple-obfs": "obfs"}.get(parts[0], parts[0])
            opts = {}
            for part in parts[1:]:
                key, _, value = part.partition("=")
                opts[{"obfs": "mode", "obfs-host": "host"}.get(key, key)] = value or True
            p["plugin-opts"] = opts
    elif protocol in {"vmess", "vless"}:
        p["uuid"] = urllib.parse.unquote(userinfo)
        if protocol == "vmess":
            p.update({"alterId": int(q.get("alterId", 0)), "cipher": q.get("encryption", "auto")})
        if q.get("flow"):
            p["flow"] = q["flow"]
    elif protocol == "tuic":
        p.update({"uuid": urllib.parse.unquote(parsed.username or ""),
                  "password": urllib.parse.unquote(parsed.password or "")})
        if q.get("congestion_control"):
            p["congestion-controller"] = q["congestion_control"]
        if "udp_relay_mode" in q:
            p["udp-relay-mode"] = q["udp_relay_mode"]
    elif protocol in {"http", "socks5"}:
        if parsed.username is not None:
            p["username"] = urllib.parse.unquote(parsed.username)
            p["password"] = urllib.parse.unquote(parsed.password or "")
        if scheme == "https":
            p["tls"] = True
    else:
        p["password" if protocol != "hysteria" else "auth-str"] = urllib.parse.unquote(userinfo) or q.get("auth", "")
    error = apply_transport(p, q)
    if protocol in {"hysteria", "hysteria2"}:
        for src, dst in {"obfs": "obfs", "obfs-password": "obfs-password", "upmbps": "up", "downmbps": "down",
                         "up": "up", "down": "down", "mport": "ports"}.items():
            if src in q:
                p[dst] = q[src]
    allowed = {"type", "security", "sni", "peer", "servername", "allowInsecure", "insecure", "skip-cert-verify",
               "alpn", "fp", "pbk", "sid", "flow", "encryption", "path", "host", "serviceName", "mode",
               "plugin", "obfs", "obfs-password", "upmbps", "downmbps", "up", "down", "auth", "mport",
               "congestion_control", "udp_relay_mode", "alterId", "pinSHA256"}
    # These share-link hints have no corresponding Mihomo Reality setting.
    # Accept only the known no-header TCP mode; never silently drop HTTP camouflage.
    if protocol == "vless":
        if q.get("security") == "reality":
            allowed.add("spx")
        if q.get("type", "tcp") in ("tcp", ""):
            allowed.add("headerType")
            if q.get("headerType", "none") not in ("none", ""):
                error = "暂不支持 headerType 的非 none TCP 伪装模式"
    unknown = sorted(set(q) - allowed)
    duplicates = sorted({key for key, _ in q_pairs if sum(k == key for k, _ in q_pairs) > 1})
    if unknown or duplicates:
        details = []
        if unknown: details.append("暂不支持的参数：" + "、".join(unknown))
        if duplicates: details.append("重复参数：" + "、".join(duplicates))
        error = "；".join(details) + "；原始参数已保留"
    if protocol == "ss" and p.get("plugin") not in (None, "obfs", "v2ray-plugin"):
        error = "暂不转换此 Shadowsocks 插件；原始参数已保留"
    if protocol == "vless" and q.get("encryption", "none") != "none":
        error = "暂不转换此 VLESS encryption 参数"
    if q.get("mode") not in (None, "", "gun"):
        error = "暂不转换此传输 mode 参数"
    return p, {"uri": uri, "parameters": q}, error


def apply_transport(p: dict, q: dict) -> str | None:
    protocol = p["type"]
    security = q.get("security", "")
    if security not in ("", "none", "tls", "reality"):
        return "暂不转换此 security 参数"
    if security in {"tls", "reality"}:
        p["tls"] = True
    if protocol in {"trojan", "hysteria", "hysteria2", "tuic", "anytls"}:
        p["tls"] = True
    sni = q.get("sni") or q.get("peer") or q.get("servername")
    if sni:
        p["sni" if protocol in {"trojan", "hysteria", "hysteria2", "tuic", "anytls"} else "servername"] = sni
    for key in ("allowInsecure", "insecure", "skip-cert-verify"):
        if key in q:
            p["skip-cert-verify"] = as_bool(q[key])
    if q.get("alpn"):
        p["alpn"] = q["alpn"].split(",")
    if q.get("fp"):
        p["client-fingerprint"] = q["fp"]
    if q.get("pinSHA256"):
        p["fingerprint"] = q["pinSHA256"]
    if security == "reality":
        if not q.get("pbk"):
            return "Reality 缺少 public key"
        p["reality-opts"] = {"public-key": q["pbk"], "short-id": q.get("sid", "")}
    network = q.get("type", "tcp") or "tcp"
    if network == "ws":
        p["network"] = "ws"
        p["ws-opts"] = {"path": q.get("path") or "/"}
        if q.get("host"):
            p["ws-opts"]["headers"] = {"Host": q["host"]}
    elif network == "grpc":
        p["network"] = "grpc"
        p["grpc-opts"] = {"grpc-service-name": q.get("serviceName") or q.get("path", "")}
    elif network not in ("tcp", "none"):
        return "暂不转换此传输类型；原始参数已保留"
    elif q.get("host") or q.get("path"):
        return "TCP 含额外 host/path 参数；请使用机场的 Clash 订阅"
    return None


def singbox_to_mihomo(raw: dict) -> tuple[dict, str | None]:
    protocol = {"shadowsocks": "ss", "socks": "socks5"}.get(raw["type"], raw["type"])
    p = {"type": protocol, "name": raw.get("tag", ""), "server": raw.get("server"),
         "port": raw.get("server_port"), "udp": True}
    mappings = {"uuid": "uuid", "password": "password", "username": "username", "method": "cipher",
                "security": "cipher", "alter_id": "alterId", "flow": "flow", "plugin": "plugin",
                "auth_str": "auth-str", "up_mbps": "up", "down_mbps": "down",
                "congestion_control": "congestion-controller", "udp_relay_mode": "udp-relay-mode"}
    for src, dst in mappings.items():
        if src in raw:
            p[dst] = raw[src]
    supported = {"ss", "vmess", "vless", "trojan", "socks5", "http", "hysteria2", "tuic", "anytls"}
    if protocol not in supported:
        return p, "已提取 sing-box 节点，但暂不转换此协议"
    allowed = set(mappings) | {"type", "tag", "server", "server_port", "tls", "transport", "obfs", "version"}
    if set(raw) - allowed:
        return p, "sing-box 含暂不转换的字段（例如 detour/multiplex）；原始配置已保留"
    if raw.get("version") not in (None, "5", 5):
        return p, "仅支持 sing-box SOCKS5 转换"
    if raw.get("plugin"):
        return p, "sing-box 插件参数请使用原始核心运行"
    tls = raw.get("tls", {})
    if set(tls) - {"enabled", "server_name", "insecure", "alpn", "utls", "reality"}:
        return p, "sing-box 含暂不转换的 TLS 字段"
    q = {"security": "tls" if tls.get("enabled") else "none", "sni": tls.get("server_name", ""),
         "insecure": tls.get("insecure", False), "alpn": ",".join(tls.get("alpn", []))}
    utls = tls.get("utls", {})
    if set(utls) - {"enabled", "fingerprint"}:
        return p, "sing-box 含暂不转换的 uTLS 字段"
    if utls.get("enabled"):
        q["fp"] = utls.get("fingerprint", "chrome")
    reality = tls.get("reality", {})
    if set(reality) - {"enabled", "public_key", "short_id"}:
        return p, "sing-box 含暂不转换的 Reality 字段"
    if reality.get("enabled"):
        q.update(security="reality", pbk=reality.get("public_key"), sid=reality.get("short_id", ""))
    error = apply_transport(p, q)
    if error:
        return p, error
    transport = raw.get("transport", {})
    if transport:
        kind = transport.get("type")
        if kind == "ws" and not set(transport) - {"type", "path", "headers", "max_early_data", "early_data_header_name"}:
            p["network"] = "ws"
            p["ws-opts"] = {dst: transport[src] for src, dst in {
                "path": "path", "headers": "headers", "max_early_data": "max-early-data",
                "early_data_header_name": "early-data-header-name"}.items() if src in transport}
        elif kind == "grpc" and not set(transport) - {"type", "service_name"}:
            p["network"] = "grpc"
            p["grpc-opts"] = {"grpc-service-name": transport.get("service_name", "")}
        else:
            return p, "sing-box 含暂不转换的 transport 字段"
    if raw.get("obfs"):
        if protocol != "hysteria2" or set(raw["obfs"]) - {"type", "password"}:
            return p, "sing-box 含暂不转换的 obfs 字段"
        p["obfs"] = raw["obfs"]["type"]
        p["obfs-password"] = raw["obfs"].get("password", "")
    return p, None


def make_node(p: dict, raw: dict | str, fmt: str, error: str | None = None) -> dict:
    p = copy.deepcopy(p)
    server = p.get("server")
    if not isinstance(server, str) or not server.strip() or any(c.isspace() for c in server):
        raise SubscriptionError("节点缺少有效服务器地址")
    server = server.strip("[]")
    p["server"], p["port"] = server, valid_port(p.get("port"))
    name = str(p.get("name") or server)
    p["name"] = name
    try:
        server_ip = str(ipaddress.ip_address(server))
    except ValueError:
        server_ip = None
    if p.get("dialer-proxy") or p.get("underlying-proxy"):
        error = "节点依赖其他代理；不能单独导出，原始参数已保留"
    for required in {"ss": ("cipher", "password"), "ssr": ("cipher", "password", "protocol", "obfs"),
                     "vmess": ("uuid",), "vless": ("uuid",), "trojan": ("password",),
                     "hysteria2": ("password",), "anytls": ("password",),
                     "tuic": ("uuid", "password")}.get(p["type"], ()):
        if not p.get(required):
            error = "节点缺少必需的认证字段；原始参数已保留"
    # 同地址但密码/传输不同的节点必须保留；名称变化不改变节点身份。
    identity = {k: v for k, v in p.items() if k != "name"}
    if error:
        original = copy.deepcopy(raw)
        if isinstance(original, dict):
            for k in ("name", "tag", "ps", "uri"):
                original.pop(k, None)
        identity["unconverted"] = original
    return {"id": digest(identity), "name": name, "protocol": p["type"],
            "server": server, "server_port": p["port"], "server_ip": server_ip,
            "location": infer_location(name),
            "auth": {k: p[k] for k in ("username", "password", "uuid", "cipher", "auth-str") if k in p},
            "tls": {k: p[k] for k in ("tls", "sni", "servername", "skip-cert-verify", "alpn", "client-fingerprint", "reality-opts") if k in p},
            "transport": {k: p[k] for k in ("network", "ws-opts", "grpc-opts") if k in p},
            "format": fmt, "raw": raw, "mihomo_proxy": p if not error else None,
            "export_error": error, "ip": None, "port": None, "proxy_url": None,
            "socks5_url": None, "endpoint_status": "not_configured", "sources": [], "aliases": [name]}


def yaml_load(text: str):
    try:
        import yaml
    except ImportError as exc:
        raise SubscriptionError("解析 YAML 需要 PyYAML：python -m pip install -r requirements.txt") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        # YAML 错误经常带有密码/订阅原文，不直接输出异常内容。
        raise SubscriptionError("YAML 语法错误") from exc


def parse_subscription(text: str, depth: int = 0) -> tuple[list[dict], list[dict]]:
    if depth > 3:
        raise SubscriptionError("Base64 嵌套超过限制")
    text = text.lstrip("\ufeff").strip()
    if not text:
        raise SubscriptionError("订阅内容为空")
    nodes, errors = [], []
    document = None
    if text[:1] in ("{", "["):
        try:
            document = json.loads(text)
        except json.JSONDecodeError:
            pass
    if document is None and (re.search(r"(?m)^\s*(?:proxies|outbounds|proxy-providers|server)\s*:", text)
                             or text.startswith("- ")):
        document = yaml_load(text)
    if document is not None:
        if isinstance(document, dict):
            if "proxies" in document:
                items, fmt = document["proxies"], "clash"
            elif "outbounds" in document:
                items, fmt = document["outbounds"], "sing-box"
            elif "server" in document:
                items = [document]
                fmt = "sing-box" if "server_port" in document else "clash"
            else:
                raise SubscriptionError("没有内嵌节点；仅有 proxy-providers 时请传入其实际订阅地址")
        elif isinstance(document, list):
            items, fmt = document, "auto"
        else:
            raise SubscriptionError("JSON/YAML 顶层必须为对象或节点数组")
        if not isinstance(items, list):
            raise SubscriptionError("proxies/outbounds 必须是数组")
        for index, item in enumerate(items, 1):
            try:
                if isinstance(item, str):
                    p, raw, error = parse_uri(item)
                    node = make_node(p, raw, "uri", error)
                elif isinstance(item, dict):
                    kind = item.get("type")
                    if kind in {"direct", "block", "reject", "dns", "selector", "urltest", "select", "url-test", "fallback", "load-balance"}:
                        continue
                    if not isinstance(kind, str):
                        raise SubscriptionError("节点缺少 type 字段")
                    item_fmt = ("sing-box" if "server_port" in item else "clash") if fmt == "auto" else fmt
                    if item_fmt == "sing-box":
                        p, error = singbox_to_mihomo(item)
                    else:
                        p, error = item, None
                    node = make_node(p, copy.deepcopy(item), item_fmt, error)
                else:
                    raise SubscriptionError("节点必须是对象或分享链接")
                canonical(node)
                nodes.append(node)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                errors.append({"item": index, "message": "节点字段无效，已跳过；请检查原订阅该条记录"})
        return nodes, errors
    lines = [(i, line.strip()) for i, line in enumerate(text.splitlines(), 1)
             if line.strip() and not line.lstrip().startswith(("#", ";", "//"))]
    if not any(re.match(r"^[a-zA-Z][\w+.-]*://", line) for _, line in lines):
        try:
            decoded = b64decode(text)
        except SubscriptionError as exc:
            raise SubscriptionError("无法识别订阅格式（支持 URI、Base64、Clash YAML、sing-box JSON）") from exc
        return parse_subscription(decoded, depth + 1)
    for index, line in lines:
        try:
            p, raw, error = parse_uri(line)
            nodes.append(make_node(p, raw, "uri", error))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            errors.append({"item": index, "message": "节点链接无效或协议不支持，已跳过"})
    return nodes, errors


def merge_nodes(nodes: list[dict]) -> list[dict]:
    merged = {}
    for node in nodes:
        if node["id"] not in merged:
            merged[node["id"]] = node
            continue
        current = merged[node["id"]]
        for key in ("sources", "aliases"):
            current[key] = list(dict.fromkeys(current[key] + node[key]))
        if current["location"]["country_code"] is None and node["location"]["country_code"]:
            current["location"] = node["location"]
            current["name"] = node["name"]
            if current["mihomo_proxy"] is not None:
                current["mihomo_proxy"]["name"] = node["name"]
    return sorted(merged.values(), key=lambda n: n["id"])


def source_id(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def read_source(source: str, timeout: float = 20, retries: int = 2,
                user_agent: str = "clash.meta", max_bytes: int = 20 * 1024 * 1024) -> str:
    if not source.lower().startswith(("https://", "http://")):
        with Path(source).open("rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise SubscriptionError("订阅文件超过大小限制")
        return data.decode("utf-8-sig")
    for attempt in range(retries + 1):
        try:
            request = urllib.request.Request(source, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise SubscriptionError("订阅响应超过大小限制")
            return data.decode("utf-8-sig")
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            if code not in {408, 429, 500, 502, 503, 504} or attempt == retries:
                raise SubscriptionError(f"下载失败，HTTP {code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt == retries:
                raise SubscriptionError("下载失败：连接错误或超时") from exc
        time.sleep(min(2 ** attempt, 4))
    raise SubscriptionError("下载失败")


def atomic_write(path: str | Path, content: str):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def build_mihomo(nodes: list[dict], start_port: int = 20000, listen: str = "127.0.0.1",
                  advertise_ip: str | None = None, previous: list[dict] | None = None,
                  *, allow_empty: bool = False) -> dict:
    """生成多端口配置，每个监听器携带 node_name 和 location，便于按地区取用端口。

    这两个字段是供调用方读取的自定义元数据，不参与 Mihomo 转发规则；
    location 与节点 JSONL 的结构一致，位置来自节点标签，verified=False 表示未验证出口位置。
    """
    valid_port(start_port)
    bind_ip = ipaddress.ip_address(listen)
    advertised = ipaddress.ip_address(advertise_ip or listen)
    if advertised.is_unspecified:
        raise SubscriptionError("监听所有地址时必须用 --advertise-ip 指定客户端访问的 IP")
    if bind_ip.version != advertised.version:
        raise SubscriptionError("listen 与 advertise-ip 必须使用相同 IP 版本")
    if bind_ip.is_loopback and bind_ip != advertised:
        raise SubscriptionError("监听回环地址时 advertise-ip 必须与 listen 相同")
    eligible = [node for node in nodes if node["mihomo_proxy"] is not None]
    # 只有明确过滤掉全部节点时，才允许导出无监听器的空池，避免旧禁用节点残留。
    if not eligible and (nodes or not allow_empty):
        raise SubscriptionError("没有可转换为 Mihomo 的节点，未生成代理端口")
    previous_ports = {}
    for node in previous or []:
        port = node.get("port")
        if isinstance(port, int) and not isinstance(port, bool) and start_port <= port <= 65535:
            previous_ports[node["id"]] = port
    used, assigned = set(), {}
    for node in eligible:
        port = previous_ports.get(node["id"])
        if port is not None and port not in used:
            assigned[node["id"]] = port
            used.add(port)
    candidate = start_port
    for node in eligible:
        if node["id"] in assigned:
            continue
        while candidate in used:
            candidate += 1
        if candidate > 65535:
            raise SubscriptionError("本地端口不足，请降低起始端口或减少节点数")
        assigned[node["id"]] = candidate
        used.add(candidate)
    config = {"mode": "rule", "log-level": "warning", "allow-lan": not bind_ip.is_loopback,
              "ipv6": True, "listeners": [], "proxies": [], "rules": ["MATCH,REJECT"]}
    host = f"[{advertised}]" if advertised.version == 6 else str(advertised)
    for node in eligible:
        port = assigned[node["id"]]
        name = "node-" + node["id"]
        proxy = copy.deepcopy(node["mihomo_proxy"])
        proxy["name"] = name
        config["proxies"].append(proxy)
        config["listeners"].append({"name": "in-" + node["id"], "type": "mixed", "listen": listen,
                                    "port": port, "udp": True, "proxy": name,
                                    # 只添加可读元数据，监听器标识、代理引用和端口保持原来的生成规则。
                                    "node_name": node.get("name") or name,
                                    "location": copy.deepcopy(node.get("location") or infer_location(node.get("name") or ""))})
        node.update(ip=str(advertised), port=port, proxy_url=f"http://{host}:{port}",
                    socks5_url=f"socks5h://{host}:{port}", endpoint_status="configured_not_checked")
    return config


def write_sqlite(path: str | Path, nodes: list[dict]):
    """当前导入集合的快照；每次运行替换全表，避免失效节点继续被取用。"""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS nodes (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, protocol TEXT NOT NULL,
            server TEXT NOT NULL, server_port INTEGER NOT NULL,
            country_code TEXT, country TEXT NOT NULL, city TEXT,
            ip TEXT, port INTEGER, proxy_url TEXT, endpoint_status TEXT NOT NULL,
            data_json TEXT NOT NULL)""")
        connection.execute("CREATE INDEX IF NOT EXISTS nodes_location ON nodes(country_code, city)")
        connection.execute("DELETE FROM nodes")
        connection.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (n["id"], n["name"], n["protocol"], n["server"], n["server_port"],
             n["location"]["country_code"], n["location"]["country"], n["location"]["city"],
             n["ip"], n["port"], n["proxy_url"], n["endpoint_status"], canonical(n)) for n in nodes])


def _read_exported_nodes(path: Path, output_format: str) -> list[dict]:
    """读取之前的导出文件，供再次生成 Mihomo 配置时复用同一节点的端口。"""
    if not path.exists():
        return []
    try:
        if output_format == "sqlite":
            with closing(sqlite3.connect(path)) as connection:
                rows = connection.execute("SELECT data_json FROM nodes").fetchall()
            nodes = [json.loads(row[0]) for row in rows]
        elif output_format == "mihomo":
            document = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(document, list):
                # 兼容把旧版 JSON 节点数组直接改为 Mihomo 格式，沿用同一目标文件。
                nodes = document
            elif isinstance(document, dict) and isinstance(document.get("listeners"), list):
                nodes = []
                for listener in document["listeners"]:
                    if not isinstance(listener, dict):
                        raise ValueError("无效的监听器")
                    proxy = listener.get("proxy", "")
                    if isinstance(proxy, str) and re.fullmatch(r"node-[0-9a-f]{64}", proxy):
                        nodes.append({"id": proxy[5:], "port": listener.get("port")})
            else:
                raise ValueError("无效的 Mihomo 配置")
        elif output_format == "json":
            nodes = json.loads(path.read_text(encoding="utf-8-sig"))
        else:
            nodes = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
                     if line.strip()]
        if not isinstance(nodes, list) or not all(isinstance(n, dict) and isinstance(n.get("id"), str)
                                               for n in nodes):
            raise ValueError("节点集合结构无效")
        return nodes
    except (ValueError, sqlite3.Error) as exc:
        raise SubscriptionError("已有输出文件格式无效，无法复用端口；请换一个输出文件路径") from exc


def _normalize_subscription_urls(
    subscription_url: str | list[str] | None,
    subscription_urls: str | list[str] | None,
) -> list[str]:
    """合并单个/多个订阅参数，保留顺序并去掉重复 URL；不拆分 URL 内的逗号等字符。"""
    urls = []
    for field, value in (("subscription_url", subscription_url), ("subscription_urls", subscription_urls)):
        if value is None:
            continue
        if isinstance(value, str):
            entries = [value]
        elif isinstance(value, list) and all(isinstance(entry, str) for entry in value):
            entries = value
        else:
            raise SubscriptionError(f"{field} 必须是订阅链接字符串、字符串列表或 None")
        for entry in entries:
            for url in entry.splitlines():
                url = url.strip()
                if not url:
                    continue
                try:
                    parsed = urllib.parse.urlsplit(url)
                    valid_url = parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
                    parsed.port  # 提前校验端口，错误消息不包含带令牌的原始 URL。
                except ValueError as exc:
                    raise SubscriptionError(f"{field} 中包含无效的 HTTP/HTTPS 订阅链接") from exc
                if not valid_url or any(c.isspace() for c in url):
                    raise SubscriptionError(f"{field} 中包含无效的 HTTP/HTTPS 订阅链接")
                urls.append(url)
    urls = list(dict.fromkeys(urls))
    if not urls:
        raise SubscriptionError("请通过 subscription_url 或 subscription_urls 提供至少一个订阅链接")
    return urls


def _load_subscription_sources(sources: list[str], workers: int, timeout: float,
                               retries: int, user_agent: str) -> tuple[list[dict], list[dict], list[dict]]:
    """并发下载/解析，按输入顺序收集结果；一个来源失败不丢弃其他来源的诊断信息。"""
    def load(source):
        sid = source_id(source)
        try:
            content = read_source(source, timeout=timeout, retries=retries, user_agent=user_agent)
            nodes, errors = parse_subscription(content)
            if not nodes and not errors:
                errors = [{"message": "此订阅没有实际代理节点"}]
        except SubscriptionError as exc:
            nodes, errors = [], [{"message": str(exc)}]
        except (OSError, ValueError, TypeError, RecursionError):
            # 网络/解析异常可能携带认证原文，报告中只保留经过控制的消息。
            nodes, errors = [], [{"message": "订阅读取或解析失败；请检查网络、格式及依赖安装"}]
        for node in nodes:
            node["sources"] = [sid]
        errors = [{"source_id": sid, **error} for error in errors]
        status = "failed" if not nodes else ("partial" if errors else "success")
        summary = {"source_id": sid, "status": status, "node_count": len(nodes), "error_count": len(errors)}
        return nodes, errors, summary

    all_nodes, all_errors, summaries = [], [], []
    with ThreadPoolExecutor(max_workers=min(workers, len(sources))) as executor:
        for nodes, errors, summary in executor.map(load, sources):
            all_nodes.extend(nodes)
            all_errors.extend(errors)
            summaries.append(summary)
    return all_nodes, all_errors, summaries


def parse_subscription_url(
    subscription_url: str | list[str] | None = None,
    output_file: str | Path | None = None,
    output_format: str = "json",
    *,
    subscription_urls: str | list[str] | None = None,
    workers: int = 4,
    timeout: float = 20,
    retries: int = 2,
    user_agent: str = "clash.meta",
    allow_partial: bool = False,
    exclude_regions: str | list[str] | None = None,
    mihomo_config: str | Path | None = None,
    start_port: int = 20000,
    listen: str = "127.0.0.1",
    advertise_ip: str | None = None,
) -> dict:
    """下载一个或多个订阅，合并节点、识别位置、统一去重后写入指定文件。

    此函数可由其他 Python 脚本直接调用，不依赖命令行参数，不打印结果，
    不启动 Mihomo，也不做节点连通性检测。解析订阅本身无需运行 Mihomo。

    参数说明：
        subscription_url:
            原有单订阅参数，可填一个 HTTP/HTTPS 链接，也兼容字符串列表。
            若使用 subscription_urls，可省略本参数；同时填写时合并两者。
            自动识别各订阅返回的
            Base64/明文节点列表、Clash/Mihomo YAML、sing-box JSON。
            链接中的令牌按原样用于下载；输出的 sources 只保存来源哈希。
        subscription_urls:
            新增的多订阅参数，默认 None，推荐传字符串列表，例如
            ["https://airport-a.example/sub?token=...", "https://airport-b.example/sub?token=..."]。
            也支持单个链接或每行一个链接的字符串；不会按逗号拆分 URL，避免破坏令牌。
            与 subscription_url 合并后去掉重复链接，每个唯一链接仅下载一次。
            不同订阅可混用 Clash、Base64、sing-box 等格式；解析后统一去重、过滤，
            最终只写一个合并文件，共用同一套代理端口，不会给每个订阅重复分配端口。
        workers:
            并发获取订阅的线程数，默认 4，范围 1~32；设为 1 可顺序获取。
            只影响订阅下载/解析，不控制采集程序使用代理的并发数。
        output_file:
            必填，最终文件路径，支持 str 或 pathlib.Path，例如
            "D:/proxy-data/nodes.jsonl"。父目录不存在会自动创建。
            相对路径基于调用程序的当前工作目录；需要固定位置时请传绝对路径。
            成功时替换旧文件内容；下载/解析失败时不覆盖旧文件。
        output_format:
            输出格式，默认 "json"，不根据文件后缀猜测格式，支持：
            - "jsonl"：UTF-8 文本，一行一个完整节点 JSON 对象。
            - "json"：UTF-8 JSON 数组，包含全部完整节点对象。
            - "sqlite"：SQLite 数据库，nodes 表保存当前节点快照；
              country_code/city/ip/port 等可直接查询，data_json 保存完整节点。
              每次成功导出替换 nodes 表全部记录，其他表不受影响。
            - "mihomo"：直接输出 mihomo.exe 使用的完整 JSON 配置，建议文件名
              为 pool.json。包含 proxies、listeners、rules 等配置，给每个节点
              分配独立 HTTP/SOCKS5 混合端口，不是普通节点 JSON 数组。
              无需额外设置 mihomo_config；地区过滤同样生效。
              每个 listeners 条目额外包含 node_name（原始节点名）、location（地区信息），
              可通过 listener["port"]、listener["location"]["country"] 直接获取端口与国家。
              location 还含 country_code、city、source、evidence、verified，结构与 JSONL 一致；
              无法识别位置时 country 为“未知”，country_code/city 为 None。
              这两个字段是脚本自定义元数据，已验证本机 Mihomo 可直接加载。
              完整节点数据（含原始参数）仍保留在返回值 nodes 中。
              启动示例：mihomo.exe -d ./mihomo_runtime -f ./pool.json
        timeout:
            每次下载网络操作的超时秒数，默认 20，范围 (0, 300]。
            不是含重试、退避等待在内的整个函数耗时上限。
        retries:
            下载失败后的最大重试次数，默认 2，范围 0~5。
            仅连接错误、超时或部分临时 HTTP 错误会重试；0 表示只尝试一次。
        user_agent:
            请求订阅使用的 User-Agent，默认 "clash.meta"。
            机场可能据此选择返回 Clash 或通用链接等订阅格式。
        allow_partial:
            默认 False。任一订阅获取失败、没有有效节点或存在损坏/不支持的记录时
            抛出 SubscriptionError，
            保留旧输出。True 则允许保存其余成功节点，并通过返回值 errors、
            complete 告知调用方；所有订阅都没有有效节点时始终报错，不覆盖旧输出。
            每个来源的状态、解析数量和错误数量在 subscriptions 中单独列出。
            只解析时，能保留 raw 但暂不能转换成 Mihomo 的节点仍正常输出。
            output_format="mihomo" 时必须能转换；True 会跳过无法转换的节点，
            在 unconverted 中报告，node_count 为实际写入核心配置的节点数。
        exclude_regions:
            可选，需要排除的地区，支持字符串、字符串列表或 None，默认 None。
            支持中文/英文名称、地区代码（不区分大小写）、旗帜、常见城市名：
            - "香港" / "HK" / "hong kong" / "🇭🇰"：排除所有香港节点。
            - ["香港", "JP"]：排除香港和日本节点，列表内可混用名称与代码。
            - "香港,日本" / "HK;JP" / "HK JP"：一个字符串指定多个地区。
            - "东京" / "Tokyo"：只排除东京，保留大阪等其他日本城市。
            - ["HK", "未知"]：同时排除香港与无法识别位置的节点。
            支持中英文逗号、分号、竖线、顿号、斜杠或换行分隔；列表中也可混用。
            None、空字符串、空列表表示不过滤；不识别的名称和错误类型会报错。
            按 location 的标签推断位置精确过滤，不匹配服务器地址等无关字段。
            未知位置默认保留，除非明确排除 "未知" / "unknown"。
            在去重之后、分配端口和写文件之前过滤；主动过滤不算解析错误。
            若全部节点被过滤，正常写出空池（SQLite 清空 nodes，核心配置不留监听器），
            避免旧文件中的禁用节点继续被取用。此时 node_count=0、filtered_count>0。
        mihomo_config:
            可选，额外生成 Mihomo 多端口配置的路径，例如 "D:/proxy-data/pool.json"。
            默认 None；jsonl/json/sqlite 格式下不指定时只解析节点，
            ip/port/proxy_url 为 None。指定后额外分配本地 IP＋端口。
            mihomo 格式本身已生成核心配置，不需要此参数；若指定其他路径，
            会额外保存一份相同配置，指定与 output_file 相同的路径也支持。
            之后需要自行启动/重载 Mihomo，这些端口才能实际转发请求。
            请求核心配置导出时，无法转换节点也受 allow_partial 控制；
            无论 allow_partial 如何设置，保留下来的非空集合中没有可转换节点时均报错。
        start_port:
            mihomo 格式或指定 mihomo_config 时生效；起始本地端口，默认 20000。
            同一输出文件里的现存节点优先复用原端口，新增节点分配空闲端口。
        listen:
            mihomo 格式或指定 mihomo_config 时生效；监听 IP，默认 "127.0.0.1"。
            例如 "0.0.0.0" 表示监听所有 IPv4 网卡，此时必须设置 advertise_ip。
        advertise_ip:
            mihomo 格式或指定 mihomo_config 时生效；写入节点 ip/proxy_url 的客户端访问 IP。
            默认与 listen 相同；跨机器使用时填写运行 Mihomo 那台机器的可达 IP。

    返回值：
        dict，包含以下字段（nodes 中包含认证信息，不建议直接打印整个返回值）：
        - output_file：最终输出文件的绝对路径。
        - output_format：规范化后的小写输出格式。
        - raw_node_count：去重前解析成功的节点数。
        - subscription_count：去掉重复 URL 后实际获取的订阅数量。
        - successful_subscription_count：至少解析出一个有效节点的订阅数（可能含部分记录错误）。
        - failed_subscription_count：获取失败或没有有效节点的订阅数。
        - subscriptions：每个来源的 source_id、status（success/partial/failed）、
          node_count（合并去重前数量）和 error_count，不含原始订阅链接。
        - before_filter_count / filtered_count / node_count：去重后过滤前/被过滤/最终输出数量。
        - excluded_regions：标准化的排除条件，如 ["HK", "JP"] 或 ["city:东京"]。
        - configured_count：已分配本地代理端口的节点数，不代表连通性检测通过。
        - mihomo_config：核心配置的绝对路径；mihomo 格式下默认等于 output_file，
          若显式指定了额外路径则返回该路径；其他格式未指定时为 None。
        - errors：失败来源/跳过记录的说明，含 source_id；有 item 时表示节点序号或原文本行号。
        - unconverted：已保留原始参数、但暂不能转换成 Mihomo 的节点摘要。
        - complete：请求的导出是否完整；允许部分导出时应检查此值。
        - nodes：完整节点列表；每条都有 location 字段，位置无法识别时为“未知”。

    异常：
        SubscriptionError：参数、下载、订阅内容、严格导出或端口配置有问题。
        OSError / sqlite3.Error：目标文件无法读写、权限不足或数据库操作失败。
        JSON/JSONL 单文件采用原子替换；SQLite 写入使用事务。
        若额外输出 mihomo_config，两个输出之间没有跨文件事务。

    调用样例（替换链接后可复制到自己的 Python 脚本）：
        from subscription_parser import parse_subscription_url

        # 样例 1：只解析订阅，输出 JSONL，位置字段及原始参数自动保留。
        result = parse_subscription_url(
            subscription_url="https://your-provider.example/sub?token=你的令牌",
            output_format="jsonl",
            output_file="D:/proxy-data/nodes.jsonl",
            exclude_regions="香港",  # 等价于 "HK"、"Hong Kong"、"🇭🇰"
        )
        print(result["node_count"], result["filtered_count"], result["output_file"])

        # 样例 2：输出 JSON 数组；只需改变格式和目标文件。
        result = parse_subscription_url(
            subscription_url="https://your-provider.example/sub?token=你的令牌",
            output_format="json",
            output_file="D:/proxy-data/nodes.json",
            exclude_regions=["香港", "JP"],  # 列表可混用中文、英文、代码、旗帜
        )

        # 样例 3：输出 SQLite，同时生成可按 IP＋端口使用的核心配置。
        result = parse_subscription_url(
            subscription_url="https://your-provider.example/sub?token=你的令牌",
            output_format="sqlite",
            output_file="D:/proxy-data/pool.db",
            mihomo_config="D:/proxy-data/pool.json",
            start_port=20000,
        )
        # 随后运行 Mihomo 加载 pool.json；此函数只生成配置，不启动核心。

        # 样例 4：直接输出 mihomo.exe 能加载的完整配置，排除香港和未知位置。
        result = parse_subscription_url(
            subscription_url="https://your-provider.example/sub?token=你的令牌",
            output_format="mihomo",
            output_file="C:/proxy-data/pool.json",
            exclude_regions=["香港", "未知"],
            start_port=20000,
        )
        # 启动：mihomo.exe -d C:/proxy-data/runtime -f C:/proxy-data/pool.json
        for node in result["nodes"]:
            print(node["name"], node["location"]["country"], node["proxy_url"])

        # 不保存返回值也可以：直接从生成的核心配置读取“端口 -> 地区”。
        import json
        from pathlib import Path
        config = json.loads(Path(result["output_file"]).read_text(encoding="utf-8"))
        for listener in config["listeners"]:
            print(listener["port"], listener["location"]["country"], listener["location"]["city"])

        # 样例 5：多个机场合并到一个 Mihomo 配置，无需填写单个 subscription_url。
        result = parse_subscription_url(
            subscription_urls=[
                "https://airport-a.example/sub?token=你的第一个令牌",
                "https://airport-b.example/sub?token=你的第二个令牌",
            ],
            output_format="mihomo",
            output_file="C:/proxy-data/pool.json",
            exclude_regions=["香港", "未知"],
            workers=4,
            allow_partial=False,  # 改为 True，才允许跳过失败订阅后发布其余节点。
        )
        print(result["subscription_count"], result["node_count"], result["complete"])
    """
    # 1. 先校验参数和目标路径，避免格式填写错误时仍发起网络请求。
    sources = _normalize_subscription_urls(subscription_url, subscription_urls)
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 32:
        raise SubscriptionError("workers 必须为 1~32 的整数")
    if not isinstance(output_format, str) or output_format.lower().strip() not in {"jsonl", "json", "sqlite", "mihomo"}:
        raise SubscriptionError("output_format 仅支持 jsonl、json、sqlite、mihomo")
    output_format = output_format.lower().strip()
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
        raise SubscriptionError("timeout 必须为 (0, 300] 范围内的秒数")
    if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 5:
        raise SubscriptionError("retries 必须为 0~5 的整数")
    if not isinstance(allow_partial, bool):
        raise SubscriptionError("allow_partial 必须为 True 或 False")
    excluded = _normalize_excluded_regions(exclude_regions)
    if not isinstance(user_agent, str) or not user_agent.strip() or "\r" in user_agent or "\n" in user_agent:
        raise SubscriptionError("user_agent 必须是有效的非空字符串")
    if not isinstance(output_file, (str, Path)) or not str(output_file).strip():
        raise SubscriptionError("output_file 必须是有效的文件路径")
    target = Path(output_file).expanduser().resolve()
    if target.is_dir():
        raise SubscriptionError("output_file 必须指向文件，不能指向目录")
    core_target = target if output_format == "mihomo" else None
    if mihomo_config is not None:
        if not isinstance(mihomo_config, (str, Path)) or not str(mihomo_config).strip():
            raise SubscriptionError("mihomo_config 必须是文件路径或 None")
        core_target = Path(mihomo_config).expanduser().resolve()
        if (core_target == target and output_format != "mihomo") or core_target.is_dir():
            raise SubscriptionError("mihomo_config 必须是独立于 output_file 的文件路径")
    if core_target is not None:
        valid_port(start_port)

    # 2. 各订阅独立下载解析，随后统一合并。来源信息跟随节点，跨来源去重时会合并来源。
    parsed_nodes, errors, subscriptions = _load_subscription_sources(
        sources, workers=workers, timeout=timeout, retries=retries, user_agent=user_agent,
    )
    nodes = merge_nodes(parsed_nodes)
    if not nodes:
        raise SubscriptionError("所有订阅均没有成功解析的节点；未写入输出文件")
    # 主动排除的地区不进入最终文件或核心配置；不影响导出完整性标志。
    before_filter_count = len(nodes)
    nodes, filtered_count = _filter_regions(nodes, excluded)
    empty_by_filter = bool(filtered_count and not nodes)
    unconverted = [{"id": n["id"], "message": n["export_error"]} for n in nodes if n["export_error"]]
    incomplete = bool(errors or (core_target is not None and unconverted))
    if incomplete and not allow_partial:
        raise SubscriptionError(
            f"导出不完整：{len(errors)} 项来源/记录错误，{len(unconverted)} 个节点暂不能转换核心配置。"
            "旧输出未覆盖；如需导出其余节点，设置 allow_partial=True"
        )
    if output_format == "mihomo":
        # 核心文件只容纳可运行的节点；允许部分导出时，未转换记录通过摘要报告。
        nodes = [n for n in nodes if n["mihomo_proxy"] is not None]

    # 3. 可选生成核心配置。先在内存中完成端口分配和校验，再修改目标文件。
    config = None
    if core_target is not None:
        previous = _read_exported_nodes(target, output_format)
        config = build_mihomo(nodes, start_port=start_port, listen=listen,
                              advertise_ip=advertise_ip, previous=previous,
                              allow_empty=empty_by_filter)

    # 4. 在写文件前完成 JSON 序列化，防止内容异常导致覆盖已有结果。
    if output_format == "jsonl":
        serialized = "".join(canonical(n) + "\n" for n in nodes)
    elif output_format == "json":
        serialized = json.dumps(nodes, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    elif output_format == "mihomo":
        serialized = json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    else:
        for node in nodes:
            canonical(node)
        serialized = None
    if config is not None and core_target != target:
        atomic_write(core_target, json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    if output_format == "sqlite":
        write_sqlite(target, nodes)
    else:
        atomic_write(target, serialized)

    # 5. 文件写入成功后返回结构化结果，调用方无需解析控制台文字。
    return {"output_file": str(target), "output_format": output_format,
            "raw_node_count": len(parsed_nodes), "node_count": len(nodes),
            "subscription_count": len(subscriptions),
            "successful_subscription_count": sum(s["node_count"] > 0 for s in subscriptions),
            "failed_subscription_count": sum(s["node_count"] == 0 for s in subscriptions),
            "subscriptions": subscriptions,
            "before_filter_count": before_filter_count, "filtered_count": filtered_count,
            "excluded_regions": sorted(excluded),
            "configured_count": sum(n["port"] is not None for n in nodes),
            "mihomo_config": str(core_target) if core_target else None,
            "errors": errors, "unconverted": unconverted, "complete": not incomplete, "nodes": nodes}


def main(argv=None) -> int:
    """执行导出命令并返回进程退出码。

    argv 为可选字符串参数列表，默认 None 时读取命令行。0 表示成功，
    1 表示操作失败，2 表示导入含错误。参数错误或帮助会抛 SystemExit。
    按参数读取订阅，成功时写入目标文件，报告可能在导入失败后仍写入。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", default=[], help="订阅 URL 或本地文件，可重复")
    parser.add_argument("--sources-file", help="每行一个订阅 URL/本地路径，# 开头为注释")
    parser.add_argument("--output", help="最终输出路径；未指定时按输出格式选择默认文件名")
    parser.add_argument("--output-format", type=str.lower, choices=["jsonl", "json", "sqlite", "mihomo"], default="jsonl",
                        help="输出格式；mihomo 为可供 mihomo.exe 直接加载的完整配置，默认 jsonl")
    parser.add_argument("--mihomo-config", help="同时导出多端口 Mihomo 配置（JSON，兼容 YAML）")
    parser.add_argument("--sqlite-db", help="同时写入 SQLite 当前快照")
    parser.add_argument("--start-port", type=int, default=20000)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--advertise-ip", help="写入 JSONL 的访问 IP，默认与 listen 相同")
    parser.add_argument("--workers", type=int, default=4, help="并发下载订阅数，默认 4")
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--user-agent", default="clash.meta", help="请求订阅使用的 User-Agent")
    parser.add_argument("--report", default="import_report.json", help="无敏感原文的导入报告")
    parser.add_argument("--allow-partial", action="store_true", help="有失败/未转换节点时也发布成功节点；默认不覆盖旧输出")
    parser.add_argument("--exclude-regions", nargs="+", action="extend", default=[],
                        help="排除地区，例如 --exclude-regions 香港 日本，或 --exclude-regions HK,JP；可重复")
    args = parser.parse_args(argv)
    if args.output is None:
        args.output = {"jsonl": "nodes.jsonl", "json": "nodes.json", "sqlite": "pool.db", "mihomo": "pool.json"}[args.output_format]
    core_output = args.mihomo_config or (args.output if args.output_format == "mihomo" else None)
    try:
        if not 1 <= args.workers <= 32 or not 0 < args.timeout <= 300 or not 0 <= args.retries <= 5:
            raise SubscriptionError("workers 取 1~32，timeout 取 (0,300]，retries 取 0~5")
        excluded = _normalize_excluded_regions(args.exclude_regions)
        if args.sources_file:
            args.source.extend(line.strip() for line in Path(args.sources_file).read_text(encoding="utf-8-sig").splitlines()
                               if line.strip() and not line.lstrip().startswith("#"))
        sources = list(dict.fromkeys(args.source))
        if not sources:
            raise SubscriptionError("请提供 --source 或 --sources-file")
        outputs = [args.output, args.report] + ([args.sqlite_db] if args.sqlite_db else [])
        if args.mihomo_config:
            if args.output_format != "mihomo" or Path(args.mihomo_config).resolve() != Path(args.output).resolve():
                outputs.append(args.mihomo_config)
        resolved = [Path(p).resolve() for p in outputs]
        if len(set(resolved)) != len(resolved):
            raise SubscriptionError("各输出文件必须使用不同路径")
        inputs = [Path(s).resolve() for s in sources if not s.lower().startswith(("http://", "https://"))]
        if args.sources_file:
            inputs.append(Path(args.sources_file).resolve())
        if set(resolved) & set(inputs):
            raise SubscriptionError("输出文件不能覆盖输入文件")
        report = {"generated_at": datetime.now(timezone.utc).isoformat(), "sources": [], "errors": []}

        all_nodes, report["errors"], report["sources"] = _load_subscription_sources(
            sources, workers=args.workers, timeout=args.timeout, retries=args.retries, user_agent=args.user_agent,
        )
        report.update(subscription_count=len(sources),
                      successful_subscription_count=sum(s["node_count"] > 0 for s in report["sources"]),
                      failed_subscription_count=sum(s["node_count"] == 0 for s in report["sources"]))
        nodes = merge_nodes(all_nodes)
        before_filter_count = len(nodes)
        nodes, filtered_count = _filter_regions(nodes, excluded)
        empty_by_filter = bool(filtered_count and not nodes)
        unconverted = [n for n in nodes if n["export_error"]]
        if args.output_format == "mihomo":
            nodes = [n for n in nodes if n["mihomo_proxy"] is not None]
        report.update(node_count=len(nodes), unconverted_count=len(unconverted),
                      output_format=args.output_format,
                      before_filter_count=before_filter_count, filtered_count=filtered_count,
                      excluded_regions=sorted(excluded),
                      unconverted=[{"id": n["id"], "message": n["export_error"]} for n in unconverted])
        has_errors = bool(report["errors"] or (core_output and unconverted))
        if (not nodes and not empty_by_filter) or (has_errors and not args.allow_partial):
            report["published"] = False
            atomic_write(args.report, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
            print("导入未发布，旧输出保持不变。请查看导入报告；允许部分结果可加 --allow-partial。", file=sys.stderr)
            return 2
        config = None
        if core_output:
            previous = _read_exported_nodes(Path(args.output), args.output_format)
            config = build_mihomo(nodes, args.start_port, args.listen, args.advertise_ip, previous,
                                  allow_empty=empty_by_filter)
        # 提前完成序列化和校验。每个文本文件原子替换；多个文件之间不是跨文件事务。
        if args.output_format == "jsonl":
            serialized = "".join(canonical(node) + "\n" for node in nodes)
        elif args.output_format == "json":
            serialized = json.dumps(nodes, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        elif args.output_format == "mihomo":
            serialized = json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        else:
            for node in nodes:
                canonical(node)
            serialized = None
        if config is not None and Path(core_output).resolve() != Path(args.output).resolve():
            atomic_write(core_output, json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        if args.sqlite_db:
            write_sqlite(args.sqlite_db, nodes)
        if args.output_format == "sqlite":
            write_sqlite(args.output, nodes)
        else:
            atomic_write(args.output, serialized)
        report.update(published=True, configured_count=sum(n["port"] is not None for n in nodes))
        atomic_write(args.report, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"已导出 {len(nodes)} 个节点，其中 {report['configured_count']} 个已分配端口，"
              f"{len(unconverted)} 个暂不能转换，按地区过滤 {filtered_count} 个。{args.output_format}：{args.output}")
        if config is not None:
            print("端口配置已生成。必须启动/重启 Mihomo 后才能使用；本次未验证节点连通性或出口 IP。")
        return 2 if has_errors else 0
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RecursionError) as exc:
        message = str(exc) if isinstance(exc, SubscriptionError) else "文件操作或参数处理失败，请检查文件权限、输入内容和端口参数"
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["--help"]))
