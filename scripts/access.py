"""Offline OIDC client material and the installed LASLOG handoff."""
from argparse import Namespace
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

import identity
import library
from common import digest, outside_git, private_file, require, write_file

REQUEST = 'oidc-web-client-request-v1'
CONFIG = 'oidc-web-client-config-v1'
FLOW = {'grant_types': ['authorization_code'], 'response_types': ['code'],
        'token_endpoint_auth_method': 'client_secret_basic'}
ENDPOINTS = ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'end_session_endpoint')
PUBLIC_FIELDS = ('issuer', 'client_id', 'client_name', 'redirect_uris', 'post_logout_redirect_uris', 'scope')
STEPS = (
    ('plan', '生成待审批 OIDC 登记请求（不登记）',
     (('issuer', '实际 HTTPS issuer', str), ('redirect-uri', '精确 HTTPS 登录回调 URI', str),
      ('post-logout-redirect-uri', '精确 HTTPS 登出后回调 URI', str), ('client-id', 'client ID', str),
      ('display-name', '客户端显示名称', str), ('scope', '所需 scope（含 openid）', list),
      ('output', '新请求文件的绝对路径', Path))),
    ('export', '从实际登记读回导出 OIDC 私有配置',
     (('request', '已审查请求文件的绝对路径', Path), ('discovery', '可信 discovery JSON 的绝对路径', Path),
      ('client-readback', 'OP 实际批准读回 JSON 的绝对路径', Path),
      ('secret-file', 'OP 单独发放的秘密文件的绝对路径（不要输入秘密）', Path),
      ('output', '新私有配置文件的绝对路径', Path))),
    ('laslog', '用已安装的助手导出 LASLOG 私有交接',
     (('root', '已安装 SSO 根目录的绝对路径', Path), ('epoch', '从 OP 独立核验的当前 epoch（非秘密）', str))),
)


def add_commands(commands):
    access = commands.add_parser('access', allow_abbrev=False, help='离线登记计划与私有交接，不联网')
    sub = access.add_subparsers(dest='access_action', required=True)
    for action, title, fields in STEPS:
        parser = sub.add_parser(action, help=title, allow_abbrev=False)
        for flag, label, kind in fields:
            parser.add_argument(f'--{flag}', required=True, help=label,
                                **({'action': 'append'} if kind is list else {'type': kind}))


def placeholder(value):
    return re.fullmatch(r'(?:todo|tbd|\?+|x{3,}|change[-_ ]?me|replace[-_ ]?me|placeholder|example|redacted|'
                        r'your[-_. ](?:client|app|issuer|domain|host|redirect|secret|password)(?:[-_. ].+)?|<[^<>]+>)',
                        value, re.IGNORECASE) or any(marker in value for marker in ('${', '#{', '{{'))


def public_text(value, longest):
    return (isinstance(value, str) and 0 < len(value) <= longest and value == value.strip()
            and value.isprintable() and not placeholder(value))


def https_uri(value, *, issuer=False):
    error = '需要实际的 HTTPS URI，不能含占位符、凭据、片段或控制字符；issuer 也不能有查询串。'
    require(public_text(value, 4096) and re.fullmatch(r'https://[A-Za-z0-9.:-]+(?:[/?][!-~]*)?', value)
            and not any(char in value for char in '\\#') and not re.search(r'%(?![0-9A-Fa-f]{2})', value)
            and not (issuer and '?' in value), error)
    uri = urlsplit(value)
    authority = re.fullmatch(r'([A-Za-z0-9.-]+)(?::([1-9][0-9]{0,4}))?', uri.netloc)
    require(authority and (not authority[2] or int(authority[2]) <= 65535), error)
    host = authority[1].lower()
    require(len(host) <= 253 and re.fullmatch(
        r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', host)
            and not any(host == suffix or host.endswith('.' + suffix) for suffix in
                        ('example.com', 'example.org', 'example.net', 'example', 'invalid', 'test', 'localhost'))
            and not any(placeholder(label) for label in host.split('.')), error)
    require(re.fullmatch(r"[A-Za-z0-9._~!$&'()*+,;=:@%/-]*", uri.path) and
            re.fullmatch(r"[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*", uri.query), error)
    decoded = unquote(uri.path, errors='strict')
    require((not decoded or decoded.isprintable()) and not any(char in decoded for char in '\\<>')
            and not any(placeholder(part) for part in decoded.split('/')), error)
    for name, item in parse_qsl(uri.query, keep_blank_values=True, errors='strict'):
        require(all(not text or text.isprintable() and not placeholder(text) for text in (name, item))
                and not re.fullmatch(r'(?:.*(?:password|passwd|secret|credential|token)(?:[-_.].*)?|'
                                     r'authorization|api[-_]?key|code|code_verifier)', name, re.IGNORECASE), error)
    return value


def scopes(values):
    require(isinstance(values, list) and 1 <= len(values) <= 100 and all(
        public_text(item, 128) and re.fullmatch(r'[\x21\x23-\x5b\x5d-\x7e]+', item) for item in values)
        and len(set(values)) == len(values) and 'openid' in values,
        'scope 必须精确逐项提供（含 openid），不能重复、使用空白、控制字符或占位符。')
    return set(values)


def client_fields(issuer, client_id, display_name, redirect, logout, requested):
    require(public_text(client_id, 128) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._~-]*', client_id),
            'client ID 无效；使用实际的不含空白的公开标识。')
    require(public_text(display_name, 128), '请提供实际客户端显示名称，不含占位符或控制字符。')
    scopes(requested)
    return {'issuer': https_uri(issuer, issuer=True), 'client_id': client_id, 'client_name': display_name,
            'redirect_uris': [https_uri(redirect)], 'post_logout_redirect_uris': [https_uri(logout)],
            'scope': ' '.join(requested), **FLOW}


def protected_dir(path):
    outside_git(path)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
            '需要当前账号所有的 0700 目录。')


def new_file(path):
    outside_git(path)
    protected_dir(path.parent)
    require(not path.exists() and not path.is_symlink(), '输出必须是尚不存在的文件，不会覆盖。')


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, 'JSON 不能含重复键。')
        data[key] = value
    return data


def load_json(path):
    outside_git(path)
    require(stat.S_ISREG(path.lstat().st_mode), 'JSON 输入须为非符号链接的普通文件。')
    limit = 256 * 1024
    with path.open('rb') as data:
        raw = data.read(limit + 1)
    require(len(raw) <= limit, 'JSON 输入超过 256 KiB。')
    data = json.loads(raw, object_pairs_hook=unique_object)
    require(isinstance(data, dict), 'JSON 输入须为对象。')
    return data


def save_json(path, data):
    new_file(path)
    write_file(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def registration(args):
    client = client_fields(args.issuer, args.client_id, args.display_name, args.redirect_uri,
                           args.post_logout_redirect_uri, args.scope)
    save_json(args.output, {'kind': REQUEST, **client})
    print('已生成待审批请求；不是实际登记、审批或凭据。请交给身份服务负责人审查。')


def one_uri(values):
    require(isinstance(values, list) and len(values) == 1, '请求须各指定一项精确登录及登出后回调 URI。')
    return values[0]


def request_fields(path):
    data = load_json(path)
    require(data.keys() == {'kind', *PUBLIC_FIELDS, *FLOW} and data['kind'] == REQUEST
            and isinstance(data['scope'], str), '需要本工具生成的 OIDC 待审批请求。')
    checked = client_fields(data['issuer'], data['client_id'], data['client_name'],
                            one_uri(data['redirect_uris']), one_uri(data['post_logout_redirect_uris']),
                            data['scope'].split(' '))
    require(data == {'kind': REQUEST, **checked}, '请求的 OIDC 流程与所支持的机密 Web 客户端不一致。')
    return checked


def discovered_routes(path, issuer):
    discovery = load_json(path)
    require(discovery.get('issuer') == issuer, '可信 discovery 的 issuer 必须与请求完全一致。')
    for name, supported in (('response_types_supported', 'code'), ('grant_types_supported', 'authorization_code'),
                            ('token_endpoint_auth_methods_supported', 'client_secret_basic')):
        if name in discovery:
            require(isinstance(discovery[name], list) and supported in discovery[name],
                    '可信 discovery 声明的流程或客户端认证方式不匹配。')
    endpoints = {name: https_uri(discovery.get(name)) for name in ENDPOINTS}
    if 'userinfo_endpoint' in discovery:
        endpoints['userinfo_endpoint'] = https_uri(discovery['userinfo_endpoint'])
    return endpoints


def export(args):
    client = request_fields(args.request)
    registered = load_json(args.client_readback)
    require(registered.keys() == {*client, 'status'} and registered['status'] == 'ACTIVE'
            and isinstance(registered['scope'], str)
            and scopes(registered['scope'].split(' ')) == scopes(client['scope'].split(' '))
            and all(registered[key] == value for key, value in client.items() if key != 'scope'),
            '需要无秘密的 OP 实际 ACTIVE 读回：issuer、客户端、回调、scope 和 OIDC 流程须与请求匹配。')
    endpoints = discovered_routes(args.discovery, client['issuer'])
    require(args.secret_file not in (args.request, args.client_readback, args.discovery), '秘密须使用单独文件。')
    with private_file(args.secret_file).open('rb') as stream:
        raw = stream.read(4098).removesuffix(b'\n')
    require(re.fullmatch(rb'[!-~]{1,4096}', raw), '秘密文件须只含一个有效值，可有单个结尾 LF。')
    secret = raw.decode('ascii')
    require(not placeholder(secret) and secret.lower() not in {'password', 'secret', 'client-secret', 'client_secret'},
            '需要 OP 为实际客户端单独发放的秘密，不接受占位符。')
    save_json(args.output, {'kind': CONFIG, **registered, **endpoints, 'client_secret': secret})
    print('已从所提供的实际读回及可信 discovery 导出私有配置。离线匹配不能证明材料来源、登记状态或秘密可用。')


def laslog(args):
    root = args.root
    require(re.fullmatch(r'[A-Za-z0-9._~-]{1,64}', args.epoch) and not placeholder(args.epoch),
            '需要 OP 负责人独立核验的当前 epoch。')
    for path in (root, root / identity.PREPARE.parent, root / identity.PLAN.parent, root / identity.MACHINE):
        protected_dir(path)
    private_file(library.pin('installed', root))
    private_file(root / 'installation.json')
    lock, _ = library.installation(root, 'sso')
    helpers = {'prepare': identity.PREPARE, 'registration': identity.REGISTRATION}
    require(set((root / identity.PREPARE.parent).iterdir()) == {root / path for path in helpers.values()},
            '助手目录含缺失或额外文件，停止执行。')
    for key, path in helpers.items():
        require(digest(private_file(root / path)) == lock['assets'][key]['sha256'], '已安装助手摘要不符，停止执行。')
    directory = root / identity.PLAN.parent
    machine = (identity.MACHINE / 'machine-secret').relative_to(identity.PLAN.parent)
    for name in (identity.PLAN.name, machine, *(name for _, name in identity.EVIDENCE)):
        private_file(directory / name)
    output = 'laslog-sso.json'
    new_file(directory / output)
    argv = [sys.executable, *identity.PYTHON, str(root / identity.REGISTRATION), 'handoff', '--plan', identity.PLAN.name,
            *(part for flag, name in identity.EVIDENCE for part in (f'--{flag}', name)),
            '--machine-secret-file', str(machine), f'--epoch={args.epoch}', '--output', output]
    try:
        subprocess.run(argv, cwd=directory, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        raise ValueError('离线助手拒绝交接；请私下核对原登记读回、当前 epoch、文件权限及安装文档。') from None
    print('已生成 registration/laslog-sso.json，仅为离线私有交接；未验证 OP 或撤销游标。')


def execute(args):
    require(sys.platform == 'linux', '私有文件与权限检查需要 Linux 主机。')
    {'plan': registration, 'export': export, 'laslog': laslog}[args.access_action](args)


def menu():
    import wizard

    try:
        action, title, fields = STEPS[wizard.choose('离线接入与交接', [title for _, title, _ in STEPS]) - 1]
    except wizard.Cancelled:
        return
    args = Namespace(access_action=action)
    for flag, label, kind in fields:
        prompt = label + ('（用空格分隔）' if kind is list else '')
        raw = input(f'{prompt}：')
        require(raw, '所有字段均需显式提供。')
        setattr(args, flag.replace('-', '_'), raw.split() if kind is list else kind(raw))
    if wizard.yes(f'确认{title}？不会联网、登记或切换服务'):
        execute(args)
