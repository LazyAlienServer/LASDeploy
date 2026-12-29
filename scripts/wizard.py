"""Line-oriented, host-local setup. All writes go through the same installers as the CLI."""
from argparse import Namespace
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from zipfile import BadZipFile

import access
import descriptor
import distribution
import library
import role_forms
import settings
import updates
import website
from common import outside_git, private_file, require, write_file

NAMES = {'sso': 'LAS SSO · 身份服务', 'laslog': 'LASLOG · 网站',
         'plugin': 'LASVCPlugin · 游戏代理插件', 'monitoring': '监控 · SSO 和网站'}
PROFILE = 'overrides.toml'


class Cancelled(Exception):
    pass


def choose(title, entries, back='返回主菜单', *, default=None):
    print('\n' + title)
    for index, label in enumerate(entries, 1):
        print(f'  {index}. {label}')
    print('  0. ' + back)
    while True:
        text = input('请选择 > ').strip() or default
        if text == '0':
            raise Cancelled
        if text in map(str, range(1, len(entries) + 1)):
            return int(text)
        print(f'请输入 0 至 {len(entries)} 之间的编号。')


def yes(question, default=False):
    field = {'key': 'confirm', 'type': 'boolean', 'label': question, 'default': default}
    return descriptor.prompt(field)[0]


def location(label, default=None, *, new=False, file=False, role=None):
    hint = f' [{default}]' if default else ''
    while True:
        raw = input(f'{label}{hint}：').strip()
        try:
            require(raw or default, '请输入路径。')
            path = Path(raw or default).expanduser().absolute()
            require(str(path).isprintable(), '目录名不能含控制字符。')
            outside_git(path)
            if new:
                require(not path.exists() and not path.is_symlink() and path.parent.is_dir(),
                        '该位置已存在或父目录不存在。请改用新目录，先创建其父目录。')
                if role and os.name == 'posix':
                    require(re.fullmatch(r'/[A-Za-z0-9_./-]+', str(path)), '请使用字母、数字及 / . _ -。')
                require(not any((p / 'installation.json').exists() for p in path.parents),
                        '请在已有安装目录以外选择新位置。')
            else:
                require(path.is_file() if file else path.is_dir(), '找不到该文件或目录。')
            return path
        except ValueError as error:
            print(error)
        except (OSError, RuntimeError):
            print('无法访问该位置，请检查路径和权限。')


def versions(lock, role):
    return '、'.join(f'{key} {value}' for key, value in library.versions(lock, role).items())


def spec_for(role):
    return {'name': NAMES[role], 'fields': role_forms.fields(role)}


def public_options(args, site):
    """Convert existing CLI arguments and site inputs back to public form keys only."""
    inputs = website.site_values(site)
    result = {}
    for field in role_forms.fields(args.role):
        if field['type'] in descriptor.PRIVATE:
            continue
        key = field['key']
        value = inputs.get(key, getattr(args, key, None))
        if isinstance(value, list):
            value = (' ' if args.role == 'sso' else ',').join(value)
        if value is not None and value != field.get('default'):
            result[key] = value
    return result


def review(args, supplied, saved):
    editing = args.command == 'profile'
    print(f'\n{NAMES[args.role]}  /  {versions(args.lock, args.role)}')
    print('回车保留方括号内的值；输入 - 恢复默认或清空可选项。Ctrl+C 取消。')
    advanced = getattr(args, 'advanced', False)
    if not advanced and any(f.get('advanced') and f['key'] not in supplied for f in args.spec['fields']):
        advanced = yes('调整高级选项？')
    while True:
        args.values, args.overrides = descriptor.collect(args.spec, supplied, interactive=True,
                                                         advanced=advanced, saved=saved)
        try:
            site = role_forms.bind(args, args.values) if args.role != 'laslog' else None
        except ValueError as error:
            print(f'请更正：{error}')
            saved, advanced = args.overrides, True
            continue
        print(f'\n配置摘要 · {versions(args.lock, args.role)}\n  目录：{args.root}')
        for field in args.spec['fields']:
            key = field['key']
            if key in args.values:
                print(f"  {field['label']}：{descriptor.display(field, args.values[key])}")
        if editing:
            question = '仅保存非敏感选项？运行配置保持不变'
        elif getattr(args, 'check', False):
            question = '执行只读预检？'
        else:
            question = '确认生成新配置？不会启动或停止服务'
        if yes(question):
            return site
        if not yes('返回修改？'):
            raise Cancelled
        saved, advanced = args.overrides, True


def prepare(args, site, *, supplied=None):
    """Collect answers before any installation directory is created."""
    if getattr(args, 'guided', False):
        if args.role != 'laslog':
            args.spec = spec_for(args.role)
        saved = args.saved
        if site:
            inputs = website.site_values(site)
            saved = {f['key']: inputs[f['key']] for f in args.spec['fields'] if f['key'] in inputs
                     and f['type'] not in descriptor.PRIVATE}
        return review(args, supplied if supplied is not None else {}, saved)
    if args.role == 'laslog':
        supplied = website.options(args, site)
        interactive = args.command == 'configure' and not args.answers
        if interactive and sys.stdin.isatty():
            review(args, supplied, {})
        else:
            args.values, args.overrides = descriptor.collect(args.spec, supplied, interactive=interactive,
                                                             advanced=getattr(args, 'advanced', False))
    else:
        args.overrides = public_options(args, site)
    return site


def configure(args, deploy, *, previous=None):
    if sys.platform != 'linux' and args.role != 'plugin':
        print('此组件的主机配置需要 Linux。请在目标机用同一发行组合运行向导。')
        return
    args.command = 'configure' if args.role in ('plugin', 'laslog') else 'install'
    args.guided = True
    args.allow_provision = previous is None
    site = None
    if args.role == 'laslog' and previous is not None:
        print(website.HOST_REQUIREMENTS)
    if previous is None:
        site_file = args.site
        if not site_file and Path('site.toml').is_file() and yes('用当前目录的 site.toml 预填站点信息？'):
            site_file = Path('site.toml')
        if site_file:
            site = settings.load(site_file)
            require(args.role in settings.roles(site), '该角色未在所选站点配置中启用。')
    args.lock = library.selected(args.assets, args.role)
    if previous is not None:
        require(library.identity(args.lock, args.role) == library.identity(previous, args.role),
                '需要原版本的同一组制品；另存配置不是版本迁移。')
    args.root = location('新安装目录', Path.home() / ('las-' + args.role), new=True, role=args.role)
    print('正在核对本机制品…')
    deploy(args, site)


def database_paths(spec):
    fields = {field['key']: field for field in spec['fields']}
    supplied = {key: descriptor.prompt(fields[key])[0] for key in ('storage', 'web_root')}
    output = location('新建数据库交付目录（私有持久位置）', new=True, role='laslog')
    return supplied, output


def database_mode():
    choices = ['使用已有数据库配置', '自动创建数据库及账号', '查看要求']
    while True:
        action = choose('网站数据库 · 回车使用已有配置', choices, default='1')
        if action == 1:
            return False
        print('仅用于授权的新站：请准备 PostgreSQL 管理连接。交付文件必须使用独立的私有持久目录，'
              '不能与安装根、公开静态目录、作品卷、制品、工具目录或临时目录重叠。'
              '同一主库已有向 PUBLIC 开放 CONNECT 的其他数据库时，请改用手工配置，不要改旧库授权。'
              '建库成果会保留，即使取消后续网站配置也不会自动回滚。')
        if action == 2 and yes('确认是授权的新站并接受保留建库成果，打开发行包的建库向导？'):
            return True


def source(args, offline, deploy):
    sources = {'download': '下载并配置组件', 'import': '导入离线发行包', 'local': '使用已有制品配置'}
    if offline:
        del sources['download']
    action = tuple(sources)[choose('安装与配置', sources.values()) - 1]
    args.role = list(NAMES)[choose('选择本机组件', [
        name + (' · 仅取件，主机配置须用 Linux' if sys.platform != 'linux' and role != 'plugin' else '')
        for role, name in NAMES.items()]) - 1]
    can_configure = sys.platform == 'linux' or args.role == 'plugin'
    if not can_configure:
        if action == 'local':
            print('此角色须在目标 Linux 主机配置；请在那里用同一组合重新下载或导入完整离线发行包。')
            return
        print('本次仅取件；在目标 Linux 主机以原标签取件，或导入同一组合的完整离线发行包后配置。')
    if args.role == 'laslog':
        print(website.HOST_REQUIREMENTS)
    if action == 'local':
        args.assets = location('已有制品目录', args.assets)
        configure(args, deploy)
        return
    lock = None
    if action == 'import':
        args.command = 'import'
        args.archive = location('完整离线 ZIP', file=True)
        args.sha256 = input('从独立可信渠道核对的 ZIP SHA-256：').strip()
    else:
        args.command = 'download'
        channel = choose('选择版本', ['最新稳定组合', '包括 RC 预发行组合', '指定历史组合标签'])
        args.include_rc = channel == 2
        args.tag = input('完整组合标签 las-set-…：').strip() if channel == 3 else None
        print('正在核对 GitHub 推荐信息和验收报告…')
        lock = distribution.recommended(include_rc=args.include_rc, tag=args.tag)
        print(f"{versions(lock, args.role)}  /  {lock['suite']}")
    default = args.assets if args.assets != Path('artifacts') else Path.home() / (args.role + '-files')
    args.assets = location('制品保存目录', default, new=True)
    if not yes('确认下载并校验？' if lock else '确认导入并校验？'):
        raise Cancelled
    print('正在获取并核对制品，请稍候…')
    lock = library.acquire(args, recommendation=lock)
    print('制品已核验，尚未配置：' + versions(lock, args.role))
    if not can_configure:
        return
    if yes('现在配置这个组件？', default=True):
        configure(args, deploy)


def existing(args, deploy):
    records = list(library.installed(None))
    require(records, '尚无本机配置记录。请先下载或选择本机制品。')
    labels = [f'{NAMES[name]}  /  {root}' for root, name, _ in records]
    root, args.role, _ = records[choose('选择要复用的组件', labels) - 1]
    args.lock, receipt = library.installation(root, args.role)
    require('confirmed_config' not in receipt, '此代理已确认切换，请从“检查与更新 → 准备版本更新或复用已有代理”调整设置。')
    profile = root / PROFILE
    require(profile.is_file() and not profile.is_symlink(), '旧记录没有保存的参数，请使用原发行工具。')
    if os.name == 'posix':
        private_file(profile)
    before = profile.read_bytes()
    args.saved = tomllib.loads(before.decode('utf-8'))
    action = choose('不覆盖现有服务、数据或密钥', ['修改保存的选项（不应用到运行目录）', '复用选项生成同版本的新目录'])
    if action == 2:
        args.assets = location('当前版本的制品目录', receipt['source'])
        configure(args, deploy, previous=args.lock)
        return
    args.command, args.root = 'profile', root
    if args.role == 'laslog':
        args.spec = descriptor.parse((root / 'release' / website.SPEC).read_bytes(), args.role)
        require(args.spec['config_version'] == receipt['config_version'], '本机描述版本不匹配。')
    else:
        args.spec = spec_for(args.role)
    args.spec['fields'] = [f for f in args.spec['fields'] if f['type'] not in descriptor.PRIVATE]
    review(args, {}, args.saved)
    with tempfile.TemporaryDirectory(dir=root) as staging:
        temp = Path(staging) / PROFILE
        write_file(temp, library.profile_text(args.overrides))
        require(not profile.is_symlink() and profile.read_bytes() == before, '参数已被其他操作修改，请重新打开。')
        temp.replace(profile)
    print('已保存非敏感选项。原服务未修改；可从此菜单选择“复用选项生成同版本的新目录”。')


def status(args, deploy):
    records, missing, damaged = library.list_records()
    if missing or damaged:
        library.report_incomplete(missing + damaged)
    labels = [f'{NAMES[name]}  /  {root}' for root, name, _ in records]
    selected = choose('检查组件状态（本机登记不是服务状态）', [*labels, '输入安装或已保留的候选目录']) - 1
    if selected < len(records):
        args.root, args.role, _ = records[selected]
    else:
        args.role = list(NAMES)[choose('选择组件', NAMES.values()) - 1]
        args.root = location('安装根或候选根，而不是升级输出目录')
    args.command = 'doctor'
    args.status_menu = True
    args.velocity = args.limbo = None
    if args.role == 'plugin':
        if yes('另核对 Velocity 和配套依赖？否则只预检插件及配置'):
            args.velocity = location('固定的官方 Velocity JAR', file=True)
            if yes('需要核对 LimboAPI JAR？默认等候方式需要'):
                args.limbo = location('固定的 LimboAPI JAR', file=True)
    deploy(args, None)


def update(args, offline):
    args.command, args.interactive = 'update', True
    args.role = list(NAMES)[choose('准备更新 · 选择本机组件', NAMES.values()) - 1]
    require(sys.platform == 'linux' or args.role == 'plugin', '请在原 Linux 主机准备此组件的更新；未获取制品。')
    roots = [root for root, _, _ in library.installed(args.role)]
    if roots:
        choice = choose('原配置目录', [*map(str, roots), '手动输入其他目录'])
        args.root = roots[choice - 1] if choice <= len(roots) else location('原配置目录')
    else:
        args.root = location('原 Velocity 根目录' if args.role == 'plugin' else '原配置目录')
    args.download = not offline and choose('目标制品', ['使用已有制品', '检查并下载推荐版本']) == 2
    args.include_rc = args.download and yes('包括 RC 预发行版本？')
    args.tag = args.answers = args.database_backup = args.backup_sha256 = None
    args.domain = args.waiting_server = None
    args.limbo = False
    args.assets = location('下载到新目录' if args.download else '新版本制品目录', args.assets, new=args.download)
    args.output = location('单独保存候选和备份的新目录', new=True, role=args.role)
    args.same_version = yes('版本相同时也准备配置？', default=args.role == 'plugin')
    if args.role == 'plugin':
        if yes('调整此代理的域名或等候方式？'):
            args.domain = input('LASLOG 域名（留空不变）：').strip() or None
            mode = choose('等候方式', ['保留原方式', 'LimboAPI', '专用等候服'])
            args.limbo = mode == 2
            if mode == 3:
                args.waiting_server = input('等候服注册名：').strip()
                require(args.waiting_server, '请选择有效的等候服。')
    elif args.role == 'sso':
        args.database_backup = location('已保全的数据库备份', file=True)
        args.backup_sha256 = input('来自独立保全记录的 SHA-256：').strip()
    if args.download and not yes('允许下载并保留核验通过的制品？'):
        raise Cancelled
    updates.execute(args, confirm=yes)


def export_monitoring(args):
    args.command, args.role = 'profile', 'monitoring'
    args.assets = location('已有制品目录', args.assets)
    args.output = location('监控配置导出目录', new=True)
    spec = spec_for(args.role)
    spec['fields'] = [f for f in spec['fields'] if f['type'] not in descriptor.PRIVATE]
    values, _ = descriptor.collect(spec, {}, interactive=True, advanced=yes('调整采集地址？'))
    site = role_forms.bind(args, values)
    print(f"导出 {values['issuer']} 和 {values['domain']} 的监控配置到 {args.output}。")
    if not yes('仅导出配置，不包含凭据？'):
        raise Cancelled
    updates.export_monitoring(args, site)


def _updates(args, offline):
    actions = {'check': '检查更新', 'prepare': '准备版本更新或复用已有代理', 'confirm': '确认已切换的网站或代理插件'}
    if offline:
        del actions['check']
    action = tuple(actions)[choose('检查与更新', actions.values()) - 1]
    if action == 'check':
        print('正在检查更新，不会切换版本…')
        library.show(check=True)
    elif action == 'prepare':
        update(args, offline)
    else:
        args.role = ('laslog', 'plugin')[choose('已手动切换的组件', [NAMES['laslog'], NAMES['plugin']]) - 1]
        args.output = location('升级输出目录（包含 prepared.json）')
        updates.confirm_update(args, confirm=yes)


def run(options, deploy):
    require(sys.stdin.isatty() and sys.stdout.isatty(), '向导需要交互终端。自动化请使用具体子命令。')
    offline = getattr(options, 'offline', False)
    print('LASDeploy · 本机配置' + ('（离线）' if offline else ''))
    try:
        library.show(check=not offline, startup=True)
    except (KeyboardInterrupt, OSError, ValueError, KeyError, TypeError):
        print('未能完成检查。可继续本机操作，请核对安装账号和本机记录。')
    if offline:
        print('离线模式下不提供联网下载和更新检查；组件状态检查可能访问本机服务。')
    print('配置完成后请按提示手动启动服务。Ctrl+C 可取消当前操作。')
    actions = ['安装与配置', '管理已有组件', '检查与更新', '应用接入', '更多工具 · 导出监控配置']
    while True:
        try:
            action = choose('主菜单', actions, back='退出')
        except (Cancelled, KeyboardInterrupt):
            return
        args = Namespace(site=options.site, assets=options.assets, saved={})
        try:
            if action == 1:
                source(args, offline, deploy)
            elif action == 2:
                manage = choose('管理已有组件', ['查看本机组件', '修改或复用已有配置', '检查组件状态'])
                if manage == 1:
                    library.show()
                elif manage == 2:
                    existing(args, deploy)
                else:
                    status(args, deploy)
            elif action == 3:
                _updates(args, offline)
            elif action == 4:
                access.menu()
            else:
                export_monitoring(args)
        except Cancelled:
            continue
        except KeyboardInterrupt:
            print('\n已取消当前操作。已核验的下载保留在本机。')
        except (OSError, KeyError, UnicodeError, tomllib.TOMLDecodeError, json.JSONDecodeError,
                BadZipFile, subprocess.SubprocessError):
            print('操作未完成。请检查输入、文件权限与组件依赖。')
        except ValueError as error:
            print(f'操作未完成：{error}')
