import re
import tomllib

from catalog import LOCK, ROOT
from common import require, write_file

EXAMPLE = (ROOT / 'config/site.example.toml').read_text('utf-8')


def domain(value):
    labels = value.split('.')
    require(1 < len(labels) and len(value) <= 253 and re.fullmatch('[a-z][a-z0-9-]*', labels[-1])
            and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', s) for s in labels)
            and not any(value == suffix or value.endswith('.' + suffix) for suffix in
                        ('example.com', 'example.org', 'example.net', 'example', 'localhost')),
            '请填写实际的小写 DNS 域名，不含协议、端口、路径或占位域名。')
    return value


def initialize(args):
    text = EXAMPLE
    if args.sso_domain or args.laslog_domain:
        require(args.sso_domain and args.laslog_domain and args.sso_domain != args.laslog_domain,
                '请同时提供两个不同的域名。')
        text = text.replace('sso.example.org', domain(args.sso_domain)).replace(
            'community.example.org', domain(args.laslog_domain))
    write_file(args.site, text)
    print('已创建站点配置。核对域名、登录期限及可选角色后执行 validate。')


def load(path):
    site = tomllib.loads(path.read_text('utf-8'))
    expected = tomllib.loads(EXAMPLE)
    require(site.keys() == expected.keys(), '站点配置分组与模板不符，勿添加秘密或额外实例。')
    for section, keys in expected.items():
        data = site[section]
        require(isinstance(data, dict) and data.keys() == keys.keys()
                and all(type(data[k]) is type(v) for k, v in keys.items()), f'请核对 [{section}] 字段和类型。')
    require(re.fullmatch('[a-z][a-z0-9-]{0,31}', site['site']['name']), '站点名使用小写字母开头的简短标识。')
    require(domain(site['sso']['domain']) != domain(site['laslog']['domain']), 'SSO 和网站须使用不同域名。')
    session = site['session']
    require(1 <= session['idle_days'] <= session['absolute_days'] <= 90, '应满足 1 ≤ 空闲天数 ≤ 绝对天数 ≤ 90。')
    game = site['minecraft']
    require(game['enabled'] or not (game['activity'] or game['waiting_server']), '游戏功能关闭时不能设置等候服或活动统计。')
    require(re.fullmatch('[A-Za-z0-9_-]{0,64}', game['waiting_server']), '等候服注册名无效。')
    require(1 <= site['backup']['retention_days'] <= 3650, '备份保留天数须为 1–3650。')
    return site


def roles(site):
    return ['sso', 'laslog'] + (['plugin'] if site['minecraft']['enabled'] else []) + (
        ['monitoring'] if site['monitoring']['enabled'] else [])


def plan(site):
    issuer, origin = ('https://' + site[role]['domain'] for role in ('sso', 'laslog'))
    print(f"{site['site']['name']} · {LOCK['suite']} · {LOCK['channel']}，不代表生产放行")
    print(f"1. install sso    单实例 {issuer}  V{LOCK['sso']['schema']}")
    print('   由身份服务管理员登记登录、资格查询和会话撤销同步，再交接私有 JSON。')
    print(f"   空闲 {site['session']['idle_days']} 天，绝对 {site['session']['absolute_days']} 天；核对登记保留期限。")
    for label, path in [('登录', '/login/oauth2/code/las-sso'), ('退出', '/logged-out'),
                        ('退出通知', '/internal/oidc/backchannel-logout')]:
        print(f'   {label}: {origin}{path}')
    print(f"2. install laslog 单实例 {origin}  V{LOCK['laslog']['schema']}，独立删除台账格式 {LOCK['laslog']['ledger_format']}")
    if site['minecraft']['enabled']:
        print(f"configure plugin → {origin}/api/v1/gateway/  等候: {site['minecraft']['waiting_server'] or 'LimboAPI'}，"
              f"活动统计: {'开' if site['minecraft']['activity'] else '关'}")
    if site['monitoring']['enabled']:
        print('install monitoring → SSO 私有指标、LASLOG 健康和站点 HTTPS；分机先建私有转发。')
    if site['backup']['enabled']:
        print(f"备份保留 {site['backup']['retention_days']} 天；在各主机执行 backup --plan 查看范围，未自动安排任务。")
