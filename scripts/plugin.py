import shutil

from catalog import LOCK
from common import digest, require, run, write_file


def properties(site):
    origin = 'https://' + site['laslog']['domain']
    expected = {'backend-uri': origin + '/api/v1/gateway/', 'confirmation-origin': origin,
                'credential-environment': 'LASLOG_GATEWAY_CREDENTIAL', 'allow-loopback-http': 'false',
                'journal-directory': 'journal'}
    if site['minecraft']['waiting_server']:
        expected['waiting-server'] = site['minecraft']['waiting_server']
    return expected


def install(args, site, inputs, root):
    plugins = root / 'plugins'
    data = plugins / 'lasvcplugin'
    (data / 'journal').mkdir(parents=True, mode=0o700)
    settings = properties(site)
    lines = []
    for line in inputs['properties'].read_text('utf-8').splitlines():
        key, sep, value = line.partition('=')
        if sep and not key.startswith('#'):
            lines.append(key + '=' + settings.get(key, value))
    if 'waiting-server' in settings:
        lines.append('waiting-server=' + settings['waiting-server'])
    write_file(data / 'gateway.properties', '\n'.join(lines) + '\n')
    shutil.copyfile(inputs['plugin'], plugins / inputs['plugin'].name)
    if not site['minecraft']['waiting_server']:
        print('使用固定 LimboAPI，须配置 pre-limbo-profile-request-plugins。')
    print('在 LASLOG 登记空网关，凭据仅由运行环境注入。先预检，再启动 Velocity 并绑定已发现的端点。')


def doctor(args, site, root):
    plugins = root / 'plugins'
    jar = plugins / LOCK['assets']['plugin']['file']
    require(not jar.is_symlink() and digest(jar) == LOCK['assets']['plugin']['sha256'], '插件 JAR 与候选不符。')
    path = plugins / 'lasvcplugin/gateway.properties'
    lines = path.read_text('utf-8').splitlines()
    for key, val in properties(site).items():
        require(f'{key}={val}' in lines, f'请核对插件 {key} 与站点配置。')
    if not site['minecraft']['waiting_server']:
        require(not any(line.strip().startswith('waiting-server') for line in lines), '站点要求使用 LimboAPI。')
    if args.velocity:
        require(digest(args.velocity) == LOCK['runtime']['velocity_sha256'], 'Velocity 不是固定的官方构建。')
        require(args.limbo or site['minecraft']['waiting_server'], '默认等候方式必须核对 LimboAPI。')
    if args.limbo:
        require(digest(args.limbo) == LOCK['runtime']['limbo_sha256'], 'LimboAPI 版本不符。')
    run(['java', '-jar', jar, 'preflight', path], cwd=root)
    if not args.velocity:
        print('仅预检插件及配置，未提供 Velocity 二进制；未验证代理运行和业务绑定。')
