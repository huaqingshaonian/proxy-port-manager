"""多机场订阅下载、差异预览和稳定端口分配。"""

import copy
import uuid
from collections import Counter
from urllib.parse import urlsplit

from backend import port_free
from subscription_parser import parse_subscription, read_source


def new_sources(text, sources):
    """解析必填的逐行 URL 文本和已有来源列表，返回去重后的新来源列表。

    默认每 60 分钟刷新，允许 HTTP/HTTPS。输入无效时抛 ValueError，
    不读写文件或访问网络。
    """
    seen = {source['url'] for source in sources}
    names = {source['name'] for source in sources}
    result = []
    for line in text.splitlines():
        url = line.strip()
        if not url or url in seen:
            continue
        try:
            parsed = urlsplit(url)
            parsed.port
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or any(c.isspace() for c in url):
                raise ValueError
        except ValueError:
            raise ValueError('每行须填写一个有效的 HTTP 或 HTTPS 订阅链接。') from None
        seen.add(url)
        name = parsed.hostname
        suffix = 2
        while name in names:
            name = f'{parsed.hostname} ({suffix})'
            suffix += 1
        names.add(name)
        result.append(dict(id=uuid.uuid4().hex, url=url, name=name,
                           interval=60, last_success=0, last_attempt=0, error=''))
    return result


def fetch_source(url):
    """下载必填的 HTTP(S) URL，返回可运行节点列表。

    下载超时参数为 15 秒且不重试。遇到空内容、部分错误或网络错误时
    抛出脱敏 ValueError，调用方应保留旧快照。
    """
    try:
        nodes, errors = parse_subscription(read_source(url, timeout=15, retries=0))
        if not nodes or errors or any(not node.get('mihomo_proxy') for node in nodes):
            raise ValueError
    except (ValueError, OSError, TypeError, RecursionError):
        raise ValueError('下载失败、订阅为空或含无效节点，已保留上次结果。') from None
    return list({node['id']: node for node in nodes}.values())


def preview_source(nodes, source_id, incoming, listen, reserved=()):
    """生成暂存节点及差异列表，无文件写入。

    nodes 和 incoming 为必填的新旧节点列表，source_id 为必填来源 ID，
    listen 为端口检查时的本机监听 IP。reserved 为额外保留的端口，默认空。
    返回 (节点列表, [(变化类型, 节点名, 端口)])，端口不足时抛 ValueError。
    """
    bound = [n for n in nodes if n.get('subscription_id') == source_id]
    free_nodes = [n for n in nodes if n.get('subscription_id') != source_id]
    by_id = {n['id']: n for n in bound}
    legacy = {n['id']: n for n in free_nodes
              if n.get('source') == '机场订阅' and not n.get('subscription_id')}
    used_ports = {n['port'] for n in nodes} | set(reserved)
    consumed = set()
    diff = []
    refreshed = []
    port = 20001

    def label(node):
        return (node['protocol'], node.get('subscription_node_name') or node['mihomo_proxy']['name'])

    counts = Counter(map(label, incoming))
    previous_counts = Counter(map(label, bound))
    previous_labels = {label(n): n for n in bound}
    exact_keys = {by_id[n['id']]['key'] for n in incoming if n['id'] in by_id}
    for node in incoming:
        previous = by_id.get(node['id']) or legacy.get(node['id'])
        name = node['name']
        marker = label(node)
        if previous is None and counts[marker] == previous_counts[marker] == 1:
            candidate = previous_labels[marker]
            # 仅按机场内唯一的同协议名称识别变更，精确匹配优先。
            if candidate['key'] not in exact_keys:
                previous = candidate
        if previous:
            consumed.add(previous['key'])
            merged = copy.deepcopy(previous)
            previous_name = label(previous)[1]
            if previous['id'] != node['id'] or previous_name != name:
                merged.update(copy.deepcopy(node))
                merged['port'] = previous['port']
                if previous['name'] != previous_name:
                    merged['name'] = previous['name']
                if previous['id'] != node['id']:
                    merged.update(status='未检测' if merged['enabled'] else '已停用',
                                  delay=None, checked='', checked_at=None)
                diff.append(('变更', name, merged['port']))
            elif not previous.get('subscription_id'):
                diff.append(('迁移', name, merged['port']))
        else:
            while port <= 65535 and (port in used_ports or not port_free(port, listen)):
                port += 1
            if port > 65535:
                raise ValueError('没有足够的本地代理端口。')
            used_ports.add(port)
            merged = copy.deepcopy(node)
            merged.update(key=uuid.uuid4().hex, port=port, pin=0, enabled=True,
                          status='未检测', delay=None, checked='')
            diff.append(('新增', name, port))
        merged.update(subscription_id=source_id, subscription_node_name=name, source='机场订阅')
        refreshed.append(merged)
    diff.extend(('移除', n['name'], n['port']) for n in bound if n['key'] not in consumed)
    replacements = {n['key']: n for n in refreshed}
    result = [replacements.pop(n['key'], n) for n in nodes
              if n.get('subscription_id') != source_id or n['key'] in consumed]
    return result + list(replacements.values()), diff
