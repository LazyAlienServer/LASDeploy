"""Describe built-in role forms and adapt answers to the existing installers."""

from pathlib import Path
import re
import tomllib

import identity
import monitoring
from common import require
from settings import EXAMPLE

_ROLES = {'sso', 'plugin', 'monitoring'}
_TEMPLATE = tomllib.loads(EXAMPLE)


def _field(key, label, kind, description, *, required=True, **options):
    return dict(key=key, label=label, type=kind, description=description, required=required, **options)


def _site_fields(role):
    yield _field('site', '站点名', 'string', '小写字母开头，最多 32 个字符，可包含小写字母、数字及连字符。',
                 required=False, default=_TEMPLATE['site']['name'])
    if role != 'plugin':
        yield _field('issuer', 'SSO 域名', 'domain', '实际使用的 SSO 公网 DNS 域名，不含协议、端口或路径。')
    yield _field('domain', 'LASLOG 域名', 'domain', '实际使用的 LASLOG 公网 DNS 域名，不含协议、端口或路径。')
    if role == 'plugin':
        yield _field('minecraft.waiting_server', '等候服注册名', 'string',
                     '填写 Velocity 中区分大小写的注册名；留空使用固定 LimboAPI。', required=False)
    elif role == 'sso':
        for key, label, description in (
            ('idle_days', '会话空闲天数', '空闲期限不得超过绝对期限。'),
            ('absolute_days', '会话绝对天数', '独立会话的最长存续期限。'),
        ):
            yield _field(key, label, 'integer', description, required=False, advanced=True,
                         default=_TEMPLATE['session'][key], min=1, max=90)


def _options(role):
    if role == 'sso':
        options = identity.OPTIONS
    elif role == 'monitoring':
        options = monitoring.OPTIONS
    else:
        return
    for name, label, help_text, kwargs in options:
        key = name.replace('-', '_')
        kind = 'private_file' if kwargs.get('type') is Path else 'string'
        required = kwargs.get('required', role == 'sso')
        repeat = kwargs.get('action') == 'append'
        attrs = {}
        if key in identity.LIMIT_DEFAULTS:
            attrs.update(default=identity.LIMIT_DEFAULTS[key], advanced=True)
        elif role == 'monitoring' and kind != 'private_file':
            attrs.update(default=kwargs.get('default', monitoring.NODE_EXPORTER_DEFAULT), advanced=True)
        if repeat:
            help_text += '；多个资源标识用空格分隔。' if role == 'sso' else '；多个地址用逗号分隔。'
        yield _field(key, label, kind, help_text, required=required, **attrs), repeat


def fields(role):
    require(role in _ROLES, '此角色没有内置配置表单。')
    return [*_site_fields(role), *(field for field, _ in _options(role))]


def bind(args, answers):
    """Bind typed answers to the existing installers without reading secrets."""
    role = args.role
    require(role in _ROLES, '此角色没有内置配置表单。')

    name = answers['site']
    require(re.fullmatch(r'[a-z][a-z0-9-]{0,31}', name), '站点名使用小写字母开头的简短标识。')
    site = {'site': {'name': name}, 'laslog': {'domain': answers['domain']}}
    if role == 'plugin':
        waiting = answers.get('minecraft.waiting_server', '')
        require(re.fullmatch(r'[A-Za-z0-9_-]{0,64}', waiting), '等候服注册名无效。')
        site['minecraft'] = {'enabled': True, 'activity': False, 'waiting_server': waiting}
        return site

    require(answers['issuer'] != answers['domain'], 'SSO 和网站须使用不同域名。')
    site['sso'] = {'domain': answers['issuer']}
    if role == 'sso':
        idle, absolute = answers['idle_days'], answers['absolute_days']
        require(idle <= absolute, '应满足 1 ≤ 空闲天数 ≤ 绝对天数 ≤ 90。')
        site['session'] = {'idle_days': idle, 'absolute_days': absolute}
    else:
        site['monitoring'] = {'enabled': True}

    for field, repeat in _options(role):
        if args.command == 'profile' and field['type'] == 'private_file':
            continue
        key = field['key']
        value = answers[key]
        if field['type'] == 'private_file':
            value = Path(value)
        elif repeat:
            value = value.split() if role == 'sso' else [item.strip() for item in value.split(',')]
        setattr(args, key, value)
    if role == 'sso':
        identity.validate_form(args)
    else:
        monitoring.targets(args)
    return site
