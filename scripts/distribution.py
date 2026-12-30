"""Resolve published recommendations and stage only the requested role's artifacts."""
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import tomllib
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

from catalog import ROLES, ROOT
from common import require

ORG = 'LazyAlienServer'
REPOSITORY = 'LASDeploy'
API = f'https://api.github.com/repos/{ORG}/{REPOSITORY}/releases'
DOWNLOAD_HOSTS = {'release-assets.githubusercontent.com', 'objects.githubusercontent.com'}
COMPONENTS = ('sso', 'laslog', 'plugin')
RUNTIME_PROOF = ('https', 'gatewayDiscovery', 'chromium', 'oidc', 'independentSessions', 'revocationAck', 'logout')
ACCEPTANCE = {'clean-install', 'postgres-recovery-check', *RUNTIME_PROOF}
HELPERS = {'prepare': 'sso_rc3_prepare.py', 'registration': 'laslog_registration.py'}
NUMBER = r'(0|[1-9][0-9]*)'
VERSION = re.compile(rf'{NUMBER}\.{NUMBER}\.{NUMBER}(?:-rc\.{NUMBER})?')
SUITE = r'set-[0-9a-f]{16}'
TAG = rf'las-({SUITE})-[0-9a-f]{{12}}'
SHA = r'[0-9a-f]{64}'
PUBLICATION = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z'
FILE = r'[a-zA-Z0-9][a-zA-Z0-9._-]*'
LOCK_MEMBER = 'LASDeploy/versions/candidate.toml'
REPORT = 'acceptance.json'
LIMIT = 1024 * 1024


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def order(version_no_v):
    """Compare canonical X.Y.Z or X.Y.Z-rc.N, with stable above its RCs."""
    message = '版本须为 X.Y.Z 或 X.Y.Z-rc.N（无 v 前缀或多余前导零）。'
    match = VERSION.fullmatch(version_no_v) if isinstance(version_no_v, str) else None
    require(match is not None, message)
    major, minor, patch, rc = match.groups()
    try:
        return int(major), int(minor), int(patch), rc is None, int(rc or 0)
    except ValueError:
        raise ValueError(message) from None


def is_prerelease(lock):
    """Classify a combination whose component and SDK versions have been validated."""
    return '-rc.' in lock['sso']['sdk'] or any('-rc.' in lock[role]['version'] for role in COMPONENTS)


def _url(repo, tag, name):
    return f'https://github.com/{ORG}/{repo}/releases/download/{tag}/{name}'


def _table(parent, key):
    value = parent.get(key)
    require(isinstance(value, dict), '推荐锁缺少必要的表。')
    return value


def _positive(table, key):
    value = table.get(key)
    require(type(value) is int and value > 0, '推荐锁的版本或运行要求不合法。')


def _assets(sso, log, plugin, sdk):
    return {
        'sso': ('LASSO', 'v' + sso, f'las-sso-{sso}.zip'),
        'sdk': ('LASSO', 'v' + sdk, f'las-sso-sdk-{sdk}.zip'),
        'laslog': ('LASLOG', 'v' + log, f'laslog-{log}.zip'),
        'image': ('LASLOG', 'v' + log, f'laslog-{log}.tar.gz'),
        'web': ('LASLOG', 'v' + log, f'laslog-web-{log}.zip'),
        'plugin': ('LASVCPlugin', 'v' + plugin, f'LASVCPlugin-{plugin}-stock-all.jar'),
        'properties': ('LASVCPlugin', 'v' + plugin, 'gateway.properties.example'),
        'plugin_info': ('LASVCPlugin', 'v' + plugin, 'version.json'),
    }


def validate_lock(lock):
    """Validate an already trusted recommendation before using its fields."""
    require(isinstance(lock, dict) and lock.get('channel') == 'recommended'
            and lock.get('production_approved') is False and _matches(SUITE, lock.get('suite')),
            '只接受已推荐的 LASDeploy 组合；推荐不代表生产部署许可。')
    acceptance = lock.get('acceptance')
    require(isinstance(acceptance, list) and all(isinstance(item, str) for item in acceptance)
            and len(set(acceptance)) == len(acceptance) and ACCEPTANCE <= set(acceptance),
            '推荐锁缺少完整验收项。')
    sso, log, plugin = (_table(lock, role) for role in COMPONENTS)
    for component in (sso, log, plugin):
        order(component.get('version'))
        require(_matches(r'[0-9a-f]{40}', component.get('commit')), '推荐锁的组件提交不合法。')
    sdk = sso.get('sdk')
    order(sdk)
    sso_version = sso['version']
    require(_matches(SHA, sso.get('starter_sha256')) and _matches(SHA, sso.get('verification_sha256'))
            and sso.get('verification') == _url('LASSO', 'v' + sso_version, f'verification-{sso_version}.json')
            and _matches('sha256:' + SHA, sso.get('reviewed_image')) and _matches('sha256:' + SHA, log.get('image_id')),
            '推荐锁的组件证据或镜像标识不合法。')
    for table, key in ((sso, 'schema'), (log, 'schema'), (log, 'ledger_format'), (plugin, 'format')):
        _positive(table, key)
    runtime = _table(lock, 'runtime')
    for key in ('java', 'velocity_java'):
        _positive(runtime, key)
    require(all(_matches(SHA, runtime.get(key)) for key in ('velocity_sha256', 'limbo_sha256')),
            '推荐锁的代理依赖摘要不合法。')

    assets = _table(lock, 'assets')
    expected = _assets(sso_version, log['version'], plugin['version'], sdk)
    require(assets.keys() == expected.keys() | HELPERS.keys(), '推荐锁的制品集合不符合发布格式。')
    for key in assets:
        entry = _table(assets, key)
        if key in HELPERS:
            name, url, fields = HELPERS[key], None, {'file', 'sha256'}
        else:
            repo, tag, name = expected[key]
            url, fields = _url(repo, tag, name), {'file', 'sha256', 'url'}
        require(entry.keys() == fields and entry.get('file') == name and entry.get('url') == url
                and _matches(SHA, entry.get('sha256')), f'推荐锁中的 {key} 制品名、地址或摘要不合法。')
    suite = hashlib.sha256(json.dumps(assets, sort_keys=True).encode()).hexdigest()[:16]
    require(lock['suite'] == 'set-' + suite, '推荐锁的组合标识与制品摘要不符。')


class _ReleaseRedirect(HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        require(parts.scheme == 'https' and parts.netloc in self.allowed, '拒绝 GitHub 以外或非 HTTPS 的下载跳转。')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _response(url, *, api=False):
    # urllib's default HTTPS handler verifies the peer and hostname.
    request = Request(url, headers={'User-Agent': 'LASDeploy'})
    if api:
        require(url.startswith((API + '?', API + '/tags/')), '拒绝不受支持的 GitHub 发行 API 地址。')
        request.add_header('Accept', 'application/vnd.github+json')
        request.add_header('X-GitHub-Api-Version', '2022-11-28')
        # This dedicated CI credential is never used for assets or redirects; generic tokens are not read.
        if token := os.environ.get('LASDEPLOY_CI_API_TOKEN'):
            require(re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', token), 'GitHub 发行 API 凭据格式无效。')
            request.add_unredirected_header('Authorization', 'Bearer ' + token)
    opener = build_opener(_ReleaseRedirect(() if api else DOWNLOAD_HOSTS))
    try:
        return opener.open(request, timeout=30 if api else 120)
    except HTTPError as error:
        if error.code == 429 or (error.code == 403 and error.headers.get('X-RateLimit-Remaining') == '0'):
            label = 'GitHub 公共 API 限流' if api else 'GitHub 制品下载限流'
            raise ValueError(f'{label}；请稍后重试或使用已核准的离线包。') from None
        if error.code == 404:
            raise ValueError('GitHub 上没有指定的公开发行或制品；请核对组合标记。') from None
        raise ValueError(f'GitHub 请求失败（HTTP {error.code}）；请重试或使用已核准的离线包。') from None
    except (OSError, HTTPException):
        raise ValueError('无法从 GitHub 读取发行或制品；请检查网络/TLS 或使用已核准的离线包。') from None


def _chunk(stream, size):
    try:
        return stream.read(size)
    except (OSError, HTTPException):
        raise ValueError('无法完整读取发行数据；请检查网络或离线包。') from None


def _read(stream, limit=LIMIT):
    data = _chunk(stream, limit + 1)
    require(len(data) <= limit, '发行元数据过大，已拒绝处理。')
    return data


def _json(data):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), '发行 JSON 有重复字段。')
        return result

    try:
        return json.loads(data, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError('发行 JSON 无效或有重复字段。') from None


def _lock(data):
    try:
        lock = tomllib.loads(data.decode('utf-8'))
    except (ValueError, RecursionError):
        raise ValueError('推荐 TOML 无效。') from None
    validate_lock(lock)
    return lock


def parse_acceptance(data, lock):
    """Parse and validate the acceptance report against the recommendation."""
    report = _json(data)
    require(isinstance(report, dict), '发行验收报告无效。')
    runtime, database = report.get('runtime'), report.get('database')
    require(report.get('status') == 'passed' and report.get('suite') == lock['suite']
            and report.get('productionApproved') is False and _matches(SHA, report.get('inputSha256'))
            and report.get('components') == {role: lock[role]['version'] for role in COMPONENTS}
            and report.get('staticPublished') is True and report.get('laslogLivenessAndReadiness') == 'UP'
            and report.get('nginxConfigTest') == report.get('stockPluginPreflight') == 'passed'
            and isinstance(runtime, dict) and all(runtime.get(key) is True for key in RUNTIME_PROOF)
            and isinstance(database, dict) and all(type(database.get(key)) is int and database[key] == expected
                                                  for key, expected in (('schema', lock['laslog']['schema']),
                                                                        ('ledgerFormat', lock['laslog']['ledger_format']),
                                                                        ('ledgerHead', 0), ('replayCheckpoint', 0))),
            '发行验收报告不完整或与推荐锁不符。')
    return report


def _api(path):
    with _response(API + path, api=True) as response:
        return _json(_read(response, 16 * LIMIT))


def _published(row):
    require(isinstance(row, dict), 'GitHub 发行列表内容无效。')
    if row.get('draft') is True or not _matches(TAG, row.get('tag_name')):
        return False
    require(row.get('draft') is False and type(row.get('prerelease')) is bool
            and _matches(PUBLICATION, row.get('published_at')), 'GitHub 组合发行的公开状态无效。')
    return True


def _latest(include_rc):
    newest = None
    for page in range(1, 101):
        rows = _api(f'?per_page=100&page={page}')
        require(isinstance(rows, list) and len(rows) <= 100, 'GitHub 发行列表格式无效。')
        for row in rows:
            if _published(row) and (include_rc or not row['prerelease']):
                if newest is None or (row['published_at'], row['tag_name']) > (newest['published_at'], newest['tag_name']):
                    newest = row
        if len(rows) < 100:
            require(newest is not None, '没有符合条件的公开推荐组合；如需预发布，请显式允许 RC 或指定组合标记。')
            return newest
    raise ValueError('GitHub 发行列表过大，拒绝从不完整的列表选择推荐组合。')


def _release_assets(row, names):
    items = row.get('assets')
    require(isinstance(items, list), 'GitHub 组合发行缺少制品列表。')
    assets = {}
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get('name'), str), 'GitHub 组合发行的制品列表无效。')
        name = item['name']
        if name in names:
            url = _url(REPOSITORY, row['tag_name'], name)
            require(name not in assets and item.get('state') == 'uploaded' and item.get('browser_download_url') == url
                    and _matches('sha256:' + SHA, item.get('digest'))
                    and type(item.get('size')) is int and item['size'] > 0,
                    'GitHub 组合发行的必要制品重复、未发布或没有可信摘要。')
            assets[name] = (url, item['digest'][7:], item['size'])
    require(assets.keys() == names, 'GitHub 组合发行缺少必要制品。')
    return assets


def _metadata(assets, name):
    url, checksum, size = assets[name]
    require(size <= LIMIT, '发行元数据过大，已拒绝处理。')
    with _response(url) as response:
        data = _read(response, size)
    require(len(data) == size and hashlib.sha256(data).hexdigest() == checksum, f'{name} 大小或摘要不符。')
    return data


def recommended(*, include_rc=False, tag=None):
    """Read a published combination; an exact tag explicitly permits its RC."""
    if tag is None:
        row = _latest(include_rc)
        tag = row['tag_name']
    else:
        require(_matches(TAG, tag), '请指定完整的 LASDeploy 组合标记 las-set-…，而非组件版本。')
        row = _api('/tags/' + tag)
        require(_published(row) and row['tag_name'] == tag, '指定的组合不是已公开发行。')
    suite = re.fullmatch(TAG, tag)[1]
    archive = f'LASDeploy-{suite}-offline.zip'
    payloads = {archive, REPORT, 'recommended.toml'}
    assets = _release_assets(row, payloads | {'SHA256SUMS'})
    expected = ''.join(f'{assets[name][1]}  {name}\n' for name in sorted(payloads)).encode('ascii')
    require(_metadata(assets, 'SHA256SUMS') == expected, 'SHA256SUMS 与同一 GitHub 发行的制品摘要不符。')
    lock = _lock(_metadata(assets, 'recommended.toml'))
    require(lock['suite'] == suite and row['prerelease'] == is_prerelease(lock),
            'GitHub 发行标记或预发布状态与推荐锁不符。')
    parse_acceptance(_metadata(assets, REPORT), lock)
    return lock


def _selection(role, directory):
    require(isinstance(role, str) and role in ROLES, '未知的分发角色。')
    directory = Path(directory)
    require(directory.is_dir() and directory.resolve() == directory.absolute() and not any(directory.iterdir()),
            '制品暂存目录必须已存在、为空且不经过符号链接。')
    return ROLES[role], directory


def _local_helper(name, checksum):
    for parent in (ROOT / 'scripts', ROOT / 'ci/helpers'):
        path = parent / name
        if path.is_file() and path.resolve() == path:
            with path.open('rb') as source:
                data = _read(source)
            # A Windows checkout may translate the trusted repository's LF files.
            if hashlib.sha256(data).hexdigest() == checksum:
                return data
            if b'\r\n' in data:
                normalized = data.replace(b'\r\n', b'\n')
                if hashlib.sha256(normalized).hexdigest() == checksum:
                    return normalized
    raise ValueError(f'当前工具没有摘要匹配的 {name}；请使用该推荐组合的离线包。')


def _stage(source, path):
    # The caller verifies all staged bytes and their component metadata before promotion.
    with path.open('xb') as output:
        while chunk := _chunk(source, LIMIT):
            output.write(chunk)


def fetch(lock, role, directory):
    """Stage only the published assets and pinned local tools required by role."""
    validate_lock(lock)
    keys, directory = _selection(role, directory)
    assets = lock['assets']
    local = {key: _local_helper(assets[key]['file'], assets[key]['sha256']) for key in keys if key in HELPERS}
    for key in keys:
        entry = assets[key]
        path = directory / entry['file']
        if key in local:
            with path.open('xb') as output:
                output.write(local[key])
        else:
            with _response(entry['url']) as source:
                _stage(source, path)


def _members(bundle):
    members = {}
    folded = set()
    for item in bundle.infolist():
        name = item.orig_filename
        parts = name.split('/')
        mode = stat.S_IFMT(item.external_attr >> 16)
        require(all(_matches(FILE, part) and not part.endswith('.') for part in parts)
                and name.casefold() not in folded and mode in (0, stat.S_IFREG) and not item.external_attr & 0x10
                and not item.flag_bits & 1 and item.compress_type in (ZIP_STORED, ZIP_DEFLATED)
                and (name == REPORT or (len(parts) >= 2 and parts[0] == 'LASDeploy')
                     or (len(parts) == 2 and parts[0] == 'artifacts')),
                '离线 ZIP 含非法路径、重复成员或不受支持的文件类型。')
        members[name] = item
        folded.add(name.casefold())
    for name in folded:
        prefix = name.rpartition('/')[0]
        while prefix:
            require(prefix not in folded, '离线 ZIP 的文件与目录路径冲突。')
            prefix = prefix.rpartition('/')[0]
    require(LOCK_MEMBER in members and REPORT in members, '离线 ZIP 缺少推荐锁或验收报告。')
    return members


def _member_metadata(bundle, item):
    require(item.file_size <= LIMIT, '离线 ZIP 的元数据过大。')
    with bundle.open(item) as stream:
        return _read(stream, item.file_size)


def offline(archive, sha256, role, directory):
    """Verify an independently pinned official ZIP, then stage the requested role."""
    require(_matches(r'[0-9a-fA-F]{64}', sha256), '请从独立可信渠道提供离线 ZIP 的 64 位 SHA-256。')
    keys, directory = _selection(role, directory)
    archive = Path(archive)
    require(archive.is_file(), '离线包必须是可读的 ZIP 文件。')
    try:
        with archive.open('rb') as source:
            require(hashlib.file_digest(source, 'sha256').hexdigest() == sha256.lower(), '离线 ZIP 的 SHA-256 不符。')
            source.seek(0)
            with ZipFile(source) as bundle:
                members = _members(bundle)
                lock = _lock(_member_metadata(bundle, members[LOCK_MEMBER]))
                parse_acceptance(_member_metadata(bundle, members[REPORT]), lock)
                assets = lock['assets']
                require({name for name in members if name.startswith('artifacts/')} ==
                        {'artifacts/' + entry['file'] for entry in assets.values()}, '离线 ZIP 的制品集合与推荐锁不符。')
                for key in keys:
                    entry = assets[key]
                    name = entry['file']
                    item = members['artifacts/' + name]
                    with bundle.open(item) as stream:
                        _stage(stream, directory / name)
    except (BadZipFile, RuntimeError, EOFError, UnicodeError, zlib.error):
        raise ValueError('离线 ZIP 损坏或不是受支持的 LASDeploy 发行包。') from None
    return lock
