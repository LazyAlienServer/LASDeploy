#!/usr/bin/env python3
"""Verify the pinned installation in an ephemeral, non-root Linux runner."""

import argparse
from contextlib import ExitStack, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from uuid import uuid4


sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
SSO_DOMAIN = 'identity.ci.invalid'
LOG_DOMAIN = 'community.ci.invalid'
BROWSER_ID, ACCESS_ID, MACHINE_ID = 'laslog-ci-browser', 'laslog-ci-access', 'laslog-ci-sync'
PG_USER = 'las_ci_admin'
LEDGER_OWNER = 'laslog_ledger_owner'
PROFILES = (
    ('laslog_business', 'laslog_ci_business', 'laslog_ci_business'),
    ('laslog_ledger', 'laslog_ci_ledger', 'laslog_ci_ledger'),
    ('laslog_ledger_admin', 'laslog_ci_ledger', 'laslog_ci_ledger_admin'),
)


class Failed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Failed(message)


def interrupt(_signum, _frame):
    # Allow the owned-process and temporary-directory cleanup to finish.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    raise Failed('installation verification interrupted')


@contextmanager
def process(stage, command, *, env, cwd, input_pipe=False, output_pipe=False, stop=signal.SIGTERM):
    try:
        child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True,
                                 stdin=subprocess.PIPE if input_pipe else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE if output_pipe else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace')
    except OSError:
        raise Failed(f'{stage}: could not start') from None
    try:
        with child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    try:
                        if stop == signal.SIGINT:  # PostgreSQL fast shutdown, signalled by the postmaster.
                            child.send_signal(stop)
                        else:
                            os.killpg(child.pid, stop)
                    except ProcessLookupError:
                        pass
                    try:
                        child.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(child.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        child.wait(timeout=10)
                        raise Failed(f'{stage}: forced shutdown') from None
    except subprocess.TimeoutExpired:
        raise Failed(f'{stage}: timed out') from None


def run(stage, *command, env, cwd, data=None, timeout=120, probe=False, capture=False, expected_exit=0):
    with process(stage, command, env=env, cwd=cwd, input_pipe=data is not None, output_pipe=capture) as child:
        output, _ = child.communicate(input=data, timeout=timeout)
        if probe and child.returncode:
            return None
        require(child.returncode == expected_exit, f'{stage}: exit {child.returncode}, expected {expected_exit}')
        return output if capture else True


def executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def toolchain(work):
    for variable in ('PG_BIN', 'JAVA25_HOME'):
        require(os.environ.get(variable) and Path(os.environ[variable]).is_absolute(),
                f'{variable} must name an absolute directory')
    pg = Path(os.environ['PG_BIN']).resolve()
    java25 = (Path(os.environ['JAVA25_HOME']) / 'bin').resolve()
    java = shutil.which('java')
    require(java, 'Java 21 must be on PATH')
    java21 = Path(java).resolve().parent
    nginx, openssl = (shutil.which(name) for name in ('nginx', 'openssl'))
    require(nginx and openssl, 'nginx and openssl must be on PATH')
    require(all(executable(path) for path in (pg / 'initdb', pg / 'postgres', pg / 'psql', java21 / 'keytool',
                                               java25 / 'java')), 'PostgreSQL, Java 21 keytool or Java 25 binary missing')
    env = {'PATH': os.pathsep.join((str(java21), str(pg), os.environ['PATH'])), 'LC_ALL': 'C.UTF-8',
           'HOME': str(work), 'TMPDIR': str(work), 'JAVA_HOME': str(java21.parent)}
    plugin_env = {**env, 'PATH': os.pathsep.join((str(java25), env['PATH'])), 'JAVA_HOME': str(java25.parent)}
    for name in ('initdb', 'postgres', 'psql'):
        version = run(f'{name} version', pg / name, '--version', env=env, cwd=work, capture=True).strip()
        require(re.fullmatch(rf'{name} \(PostgreSQL\) 18\.4(?:[ \t].*)?', version), f'{name} must be PostgreSQL 18.4')
    for major, java_env in ((21, env), (25, plugin_env)):
        version = run(f'Java {major} version', 'java', '--version', env=java_env, cwd=work, capture=True)
        require(re.search(rf'^(?:openjdk|java) {major}(?:[. +\-]|$)', version, re.MULTILINE), f'Java {major} is required')
    return pg, nginx, openssl, env, plugin_env


def fresh_port(used):
    # Do not use any well-known or installer-default listener port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        for _ in range(32):
            port = 49152 + secrets.randbelow(16384)
            if port in used:
                continue
            try:
                listener.bind((HOST, port))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                continue
            used.add(port)
            return port
    raise Failed('could not allocate a private high loopback port')


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def deploy(site, assets, env, *args, expected_exit=0):
    run('LASDeploy ' + ' '.join(args[:2]), sys.executable, '-I', '-B', ROOT / 'lasdeploy',
        '--site', site, '--assets', assets, *args, env=env, cwd=ROOT, expected_exit=expected_exit)


def install_identity(work, sso, site, assets, env, lock):
    # RC3's offline preparer only validates this test-only bcrypt-shaped field; no monitor is started.
    monitor = work / 'monitor-hash'
    alphabet = './ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    salt = ''.join(secrets.choice(alphabet) for _ in range(21)) + secrets.choice(alphabet[::16])
    digest = ''.join(secrets.choice(alphabet) for _ in range(30)) + secrets.choice(alphabet[::4])
    monitor.write_text(f'{{bcrypt}}$2b$10${salt}{digest}\n', encoding='ascii')
    deploy(site, assets, env, 'install', 'sso', '--root', sso, '--project', 'las-ci', '--kid', 'las-ci-signing',
           '--image', lock['sso']['reviewed_image'], '--db-image', 'sha256:' + '0' * 64,
           '--memory', '1g', '--cpus', '1', '--db-memory', '1g', '--db-cpus', '1', '--monitoring-hash-file', monitor,
           '--browser-client-id', BROWSER_ID, '--access-client-id', ACCESS_ID,
           '--machine-id', MACHINE_ID, '--audience', 'https://' + LOG_DOMAIN)
    for name in ('browser-secret', 'access-secret'):
        (sso / 'registration' / name).write_text(secrets.token_hex(32) + '\n', encoding='ascii')


def identity_handoff(sso, site, assets, env, epoch):
    # Exercise the shipped parsers with private synthetic fixtures, not OP readback.
    registration = sso / 'registration'
    plan = json.loads((registration / 'registration-plan.json').read_bytes())
    session = tomllib.loads(site.read_text('utf-8'))['session']
    issuer, origin = 'https://' + SSO_DOMAIN, 'https://' + LOG_DOMAIN
    internal_id = str(uuid4())
    discovery = {'issuer': issuer, 'backchannel_logout_supported': True, 'backchannel_logout_session_supported': True}
    endpoints = {}
    for claim, key, suffix in (('AUTHORIZATION_URI', 'authorization_endpoint', '/oauth2/authorize'),
                               ('TOKEN_URI', 'token_endpoint', '/oauth2/token'), ('JWK_SET_URI', 'jwks_uri', '/oauth2/jwks'),
                               ('END_SESSION_URI', 'end_session_endpoint', '/connect/logout'),
                               ('REVOCATION_URI', 'revocation_endpoint', '/oauth2/revoke')):
        endpoints[claim] = discovery[key] = issuer + suffix
    write_json(registration / 'discovery.json', discovery)
    write_json(registration / 'browser-view.json', {**plan['browser'], 'status': 'ACTIVE', 'configVersion': 1, 'id': internal_id})
    write_json(registration / 'access-view.json', {'clientId': ACCESS_ID, 'clientType': 'FIRST_PARTY', 'status': 'ACTIVE'})
    write_json(registration / 'c2-enrollment.json', {'recipient': BROWSER_ID, 'registered_client_id': internal_id,
                                                     'max_session_absolute_days': session['absolute_days']})
    write_json(registration / 'c2-head.json', {'issuer': issuer, 'recipient': BROWSER_ID, 'epoch': epoch,
                                               'oldest': 1, 'through': 0})
    shutil.copyfile(registration / 'c2-machine/machine.properties', registration / 'c2-machine-readback.properties')
    expected = {'ISSUER': issuer, 'PUBLIC_ORIGIN': origin, **endpoints, 'CLIENT_ID': BROWSER_ID, 'SCOPES': 'openid,profile',
                'SESSION_IDLE_TIMEOUT': f"PT{session['idle_days'] * 86400}S",
                'SESSION_ABSOLUTE_TIMEOUT': f"P{session['absolute_days']}D", 'REVOCATION_SYNC_CLIENT_ID': MACHINE_ID,
                'REVOCATION_SYNC_SECURITY_EPOCH': epoch, 'ACCESS_ENABLED': 'true', 'ACCESS_QUERY_BASE_URI': issuer,
                'ACCESS_CLIENT_ID': ACCESS_ID}
    for claim, name in (('CLIENT_SECRET', 'browser-secret'), ('ACCESS_CLIENT_SECRET', 'access-secret'),
                        ('REVOCATION_SYNC_CLIENT_SECRET', 'c2-machine/machine-secret')):
        expected[claim] = (registration / name).read_text('ascii').removesuffix('\n')
    deploy(site, assets, env, 'access', 'laslog', '--root', sso, '--epoch', epoch)
    handoff = registration / 'laslog-sso.json'
    require(not handoff.is_symlink() and handoff.is_file() and stat.S_IMODE(handoff.stat().st_mode) == 0o600,
            'LASLOG handoff did not produce a private file')
    require(json.loads(handoff.read_bytes()) == {f'LASLOG_SSO_{key}': value for key, value in expected.items()},
            'LASLOG handoff changed required claims or credentials')
    return handoff


def check_monitoring(work, template, assets, env, app_port):
    # The export needs neither a proxy role nor private credential files.
    site, export = work / 'monitoring.toml', work / 'monitoring'
    site.write_text(template.replace('[monitoring]\nenabled = false', '[monitoring]\nenabled = true'), encoding='utf-8')
    sso, laslog, node = f'{HOST}:19091', f'{HOST}:{app_port}', f'{HOST}:19100'
    deploy(site, assets, env, 'export-monitoring', '--output', export, '--sso-metrics-address', sso,
           '--laslog-health-address', laslog, '--node-exporter-address', node)
    prometheus = (export / 'prometheus.yml').read_text('utf-8')
    require(all(item in prometheus for item in (sso, f'http://{laslog}/actuator/health/liveness',
                f'http://{laslog}/actuator/health/readiness', f'https://{SSO_DOMAIN}/login',
                f'https://{LOG_DOMAIN}/login', 'file_sd_configs:', 'password_file: secrets/sso-metrics-password'))
            and json.loads((export / 'node-exporters.json').read_bytes()) == [{'targets': [node]}]
            and {job for job in re.findall(r'^\s*- job_name: (\S+)', prometheus, re.MULTILINE)} == {
                'las-sso', 'laslog-readiness', 'laslog-liveness', 'las-hosts-linux', 'las-external-https'},
            'monitoring export did not bind the standalone SSO, LASLOG and Linux targets')
    alerting = (export / 'alertmanager.yml').read_text('utf-8')
    grafana = (export / 'grafana.ini').read_text('utf-8')
    require('url_file: secrets/alert-webhook-url' in alerting and 'credentials_file: secrets/alert-webhook-token' in alerting
            and 'admin_password = $__file{secrets/grafana-admin-password}' in grafana
            and not re.search(r'^\s*(?:password|url|credentials):', prometheus + '\n' + alerting, re.MULTILINE)
            and not any(os.path.lexists(export / name) for name in ('secrets', 'start', 'check-config')),
            'monitoring export must reference private files without emitting credentials or runtime commands')


def await_ready(child, stage, probe, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require(child.poll() is None, f'{stage}: process exited ({child.returncode})')
        if probe():
            require(child.poll() is None, f'{stage}: process exited ({child.returncode})')
            return
        time.sleep(1)
    raise Failed(f'{stage}: readiness timed out')


@contextmanager
def database(pg, work, port, env):
    cluster = work / 'postgres'
    password = secrets.token_hex(32)
    password_file = work / 'postgres-password'
    password_file.write_text(password + '\n', encoding='ascii')
    run('initialize PostgreSQL', pg / 'initdb', '-D', cluster, '-U', PG_USER, '--pwfile', password_file,
        '--auth=scram-sha-256', '--encoding=UTF8', '--locale=C', env=env, cwd=work)
    password_file.unlink()
    pg_env = {**env, 'PATH': str(pg) + os.pathsep + env['PATH'], 'PGHOST': HOST, 'PGPORT': str(port),
              'PGUSER': PG_USER, 'PGPASSWORD': password, 'PGCONNECT_TIMEOUT': '2', 'PGDATABASE': 'postgres'}
    psql = (pg / 'psql', '-X', '-w', '-v', 'ON_ERROR_STOP=1')
    with process('PostgreSQL', (pg / 'postgres', '-D', cluster, '-h', HOST, '-p', str(port), '-k', ''),
                 env=env, cwd=work, stop=signal.SIGINT) as child:
        def is_ours():
            target = run('probe PostgreSQL', *psql, '-Atc', 'SHOW data_directory', env=pg_env, cwd=work,
                         timeout=5, probe=True, capture=True)
            if target is None:
                return False
            require(target.strip() == str(cluster), 'PostgreSQL port did not return the owned cluster')
            return True

        await_ready(child, 'PostgreSQL', is_ours, 30)
        sql = []
        services = work / 'pg_service.conf'
        with services.open('x', encoding='utf-8') as file:
            for profile, dbname, role in PROFILES:
                secret = secrets.token_hex(32)
                passfile = work / (profile + '.pass')
                passfile.write_text(f'{HOST}:{port}:{dbname}:{role}:{secret}\n', encoding='ascii')
                file.write(f'[{profile}]\nhost={HOST}\nport={port}\ndbname={dbname}\nuser={role}\npassfile={passfile}\n\n')
                sql.append(f"CREATE ROLE {role} LOGIN NOINHERIT PASSWORD '{secret}';")
        sql += [f'CREATE ROLE {LEDGER_OWNER} NOLOGIN;',
                f'GRANT {LEDGER_OWNER} TO laslog_ci_ledger_admin;',
                'CREATE DATABASE laslog_ci_business OWNER laslog_ci_business;',
                f'CREATE DATABASE laslog_ci_ledger OWNER {LEDGER_OWNER};',
                'REVOKE ALL ON DATABASE laslog_ci_business, laslog_ci_ledger FROM PUBLIC;',
                'GRANT CONNECT ON DATABASE laslog_ci_ledger TO laslog_ci_ledger, laslog_ci_ledger_admin;']
        run('provision isolated PostgreSQL roles and databases', *psql, '-qf', '-', data='\n'.join(sql) + '\n',
            env=pg_env, cwd=work)
        yield services, pg_env
        require(child.poll() is None, 'PostgreSQL exited before shutdown')
    require(child.returncode == 0, 'PostgreSQL did not shut down cleanly')


def check_nginx(nginx, work, website, port, app_port, env):
    prefix = work / 'nginx'
    prefix.mkdir()
    # Test the generated vhost with private paths and no privileged/default listener.
    config = (website / 'nginx.conf').read_text('utf-8')
    require(config.count('listen 443 ssl;') == 1 and 'proxy_pass http://127.0.0.1:8090;' in config,
            'generated Nginx listener or upstream is not the expected candidate configuration')
    config = config.replace('listen 443 ssl;', f'listen {HOST}:{port} ssl;').replace(
        'proxy_pass http://127.0.0.1:8090;', f'proxy_pass http://{HOST}:{app_port};')
    site = prefix / 'site.conf'
    site.write_text(config, encoding='utf-8')
    wrapper = prefix / 'nginx.conf'
    wrapper.write_text(f'pid {prefix}/nginx.pid;\nerror_log stderr;\nevents {{}}\nhttp {{\n    access_log off;\n'
                       + ''.join(f'    {name}_temp_path {prefix}/{name};\n' for name in
                                 ('client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'))
                       + f'    include {site};\n}}\n', encoding='utf-8')
    run('Nginx configuration test', nginx, '-t', '-e', 'stderr', '-p', str(prefix) + '/', '-c', wrapper, env=env, cwd=work)


def java_network_options(work, env, runtime, federation):
    # Java must not perform external DNS lookups for synthetic identity or gameplay endpoints.
    hosts = work / 'java-hosts'
    entries = f'{HOST} localhost\n::1 localhost\n'
    if runtime:
        entries += f'{HOST} {LOG_DOMAIN}\n'
    if federation:
        entries += f'127.0.0.2 {SSO_DOMAIN}\n'
    hosts.write_text(entries, encoding='ascii')
    jvm = (f'-Djdk.net.hosts.file={hosts}',)
    if not runtime:
        return jvm
    trust = work / 'truststore.jks'
    run('import ephemeral TLS certificate', 'keytool', '-importcert', '-noprompt', '-alias', 'las-ci-tls',
        '-file', work / 'tls.crt', '-keystore', trust, '-storetype', 'JKS', '-storepass', 'changeit', env=env, cwd=work)
    return (*jvm, f'-Djavax.net.ssl.trustStore={trust}', '-Djavax.net.ssl.trustStoreType=JKS',
            '-Djavax.net.ssl.trustStorePassword=changeit')


def application(work, website, sso, plugin, pg_env, env, app_port, args, lock, facts, jvm):
    release = website / 'release'
    jar = release / 'backend' / f'laslog-server-{lock["laslog"]["version"]}.jar'
    app = website / 'config/application.yml'
    minecraft = website / 'minecraft.yml'
    command = ('java', *jvm, '-jar', jar, f'--spring.config.additional-location={app.as_uri()},{minecraft.as_uri()}',
               f'--server.address={HOST}', f'--server.port={app_port}')
    account = None
    if args.runtime and os.environ.get('LAS_CI_FEDERATION') == 'approved':
        from runtime import register

        account = register(sso, pg_env)
    with process('LASLOG', command, env=env, cwd=release) as child:
        def ready():
            return run('probe LASLOG liveness and readiness', sys.executable, '-E', '-s', '-B', release / 'deploy/laslog.py',
                       'health', '--port', str(app_port), env=env, cwd=release, timeout=15, probe=True)

        await_ready(child, 'LASLOG', ready, 150)
        facts['laslogLivenessAndReadiness'] = 'UP'
        if args.runtime:
            from runtime import exercise

            facts['runtime'] = exercise(args.runtime, work, website, account, plugin, pg_env, app_port)
        require(child.poll() is None, 'LASLOG exited before shutdown')


def check_website_upgrade(work, website, site, assets, env, version, registered):
    names = ('installation.json', 'overrides.toml', 'website.json', 'nginx.conf', 'compose.env',
             'config/application.yml', 'config/host-tool.yml', 'release/deploy/configure.toml',
             'minecraft.yml', 'compose.minecraft.yml')
    original = {name: (website / name).read_bytes() for name in names}
    binding = json.loads(original['website.json'])
    web, storage = Path(binding['web_root']), Path(binding['storage'])
    external = (Path(binding[key]) for key in ('handoff', 'service_file', 'tls_cert', 'tls_key'))
    passfiles = (work / (name + '.pass') for name, _, _ in PROFILES)
    preserved = {path: path.read_bytes() for path in (*external, *passfiles, web / 'index.html')}
    profile = json.loads(original['config/application.yml'])['laslog']
    store_id = profile['work']['storage']['id']
    marker = storage / '.laslog-store-id'
    require(not marker.is_symlink() and marker.is_file(),
            'LASLOG startup did not leave a real storage identity marker; refusing upgrade acceptance')
    preserved[marker] = marker.read_bytes()
    require(preserved[marker] == (store_id + '\n').encode('ascii') and registered.strip() == store_id
            and profile['work']['storage']['root'] == str(storage)
            and profile['server-deletion']['ledger']['id'] == binding['ledger_id'],
            'stopped LASLOG has mismatched database, ledger or storage identity')

    def unchanged():
        return (all((website / name).read_bytes() == data for name, data in original.items())
                and all(path.read_bytes() == data for path, data in preserved.items()))

    output = work / 'website-upgrade'
    command = ('update', 'laslog', '--root', website, '--output', output, '--same-version')
    deploy(site, assets, env, *command)
    require(not os.path.lexists(output) and unchanged(), 'cancelling LASLOG update retained files or changed the original')
    rejected = work / 'unsafe-website-answers.json'
    # An existing, published root is never a valid destination. Do not disturb the prior installation to test rejection.
    write_json(rejected, {'web_root': str(web)})
    deploy(site, assets, env, *command, '--answers', rejected, '--confirm', 'prepare', expected_exit=1)
    require(not os.path.lexists(output) and unchanged(), 'LASLOG update rejection retained files or changed the original')
    deploy(site, assets, env, *command, '--confirm', 'prepare')

    candidate, backup = output / 'candidate', output / 'backup'
    new_web = web.with_name(web.name + '-' + version)
    new_binding = json.loads((candidate / 'website.json').read_bytes())
    binding.pop('ledger_owner')
    require(new_binding == {**binding, 'web_root': str(new_web)} and not os.path.lexists(new_web),
            'LASLOG upgrade changed a deployment binding or published the candidate')
    require(all(json.loads((candidate / name).read_bytes()) == json.loads(original[name])
                for name in ('config/application.yml', 'config/host-tool.yml', 'minecraft.yml')),
            'LASLOG upgrade did not preserve custody, Minecraft keys, ledger or storage configuration')
    compose = (candidate / 'compose.env').read_text('utf-8').splitlines()
    minecraft_mount, = json.loads((candidate / 'compose.minecraft.yml').read_bytes())['services']['laslog']['volumes']
    nginx = (candidate / 'nginx.conf').read_text('utf-8')
    require({f'LASLOG_STORAGE={storage}', f'LASLOG_CONFIG_DIR={candidate / "config"}'} <= set(compose)
            and minecraft_mount['source'] == str(candidate / 'minecraft.yml') and minecraft_mount['read_only'] is True
            and all(item in nginx for item in (f'root {new_web};', f'ssl_certificate {binding["tls_cert"]};',
                                               f'ssl_certificate_key {binding["tls_key"]};')),
            'LASLOG candidate retained stale mounts or lost its TLS or static path bindings')
    require(not any(os.path.lexists(candidate / name) for name in ('install-ledger', 'prepare-site'))
            and 'ledger_owner' not in tomllib.loads((candidate / 'overrides.toml').read_text('utf-8')),
            'LASLOG upgrade must not retain fresh installation commands or ledger owner options')
    prepared = json.loads((output / 'prepared.json').read_bytes())
    require(prepared['source'] == str(website) and prepared['from'] == prepared['versions'] == {'laslog': version}
            and prepared['backup'] == {name: hashlib.sha256(data).hexdigest() for name, data in original.items()}
            and {path.relative_to(backup).as_posix() for path in backup.rglob('*') if not path.is_dir()} == original.keys()
            and all((backup / name).read_bytes() == data for name, data in original.items()) and unchanged(),
            'LASLOG upgrade backup did not exactly preserve the original managed configuration')
    # No container has been switched to this candidate, even though both versions are equal.
    def listing():
        return run('list installed websites', sys.executable, '-I', '-B', ROOT / 'lasdeploy', 'list',
                   env=env, cwd=ROOT, capture=True)

    registered_before = listing()
    require(str(website) in registered_before and str(candidate) not in registered_before,
            'staging an update replaced the active site')
    acknowledgement = ('confirm-update', 'laslog', '--output', output)
    deploy(site, assets, env, *acknowledgement)
    deploy(site, assets, env, *acknowledgement, '--confirm', 'switched', expected_exit=1)
    require(listing() == registered_before and unchanged() and not new_web.exists(),
            'confirmation before cutover changed the installed version, content or live settings')


def verify(work, args, lock):
    pg, nginx, openssl, env, plugin_env = toolchain(work)
    site = work / 'site.toml'
    template = (ROOT / 'config/site.example.toml').read_text('utf-8').replace(
        'sso.example.org', SSO_DOMAIN).replace('community.example.org', LOG_DOMAIN)
    site.write_text(template.replace('[minecraft]\nenabled = false', '[minecraft]\nenabled = true'), encoding='utf-8')
    require(tomllib.loads(site.read_text('utf-8'))['minecraft']['enabled'] is True, 'could not enable Minecraft in site template')
    deploy(site, args.assets, env, 'validate')
    facts = {'suite': lock['suite'], 'postgres': '18.4', 'laslogJava': 21, 'stockPluginJava': 25,
             'inputSha256': hashlib.sha256((ROOT / 'versions/candidate.toml').read_bytes()).hexdigest(),
             'components': {name: lock[name]['version'] for name in ('sso', 'laslog', 'plugin')},
             'identityHandoff': 'synthetic-offline', 'productionApproved': False}
    if not args.runtime:
        facts['notVerified'] = ['real-sso-federation', 'velocity-runtime', 'gameplay']
    elif os.environ.get('LAS_CI_FEDERATION') != 'approved':
        facts['notVerified'] = ['real-sso-federation', 'gameplay']
    else:
        facts['notVerified'] = ['gameplay']
    sso, website, plugin, storage, web = (work / name for name in ('sso', 'website', 'plugin', 'storage', 'web'))
    install_identity(work, sso, site, args.assets, env, lock)
    tls_cert, tls_key = work / 'tls.crt', work / 'tls.key'
    run('generate ephemeral TLS certificate', openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
        '-subj', '/CN=' + LOG_DOMAIN, '-addext', f'subjectAltName=DNS:{LOG_DOMAIN},DNS:{SSO_DOMAIN}',
        '-keyout', tls_key, '-out', tls_cert, env=env, cwd=work)
    federation = args.runtime is not None and os.environ.get('LAS_CI_FEDERATION') == 'approved'
    jvm = java_network_options(work, env, args.runtime, federation)
    storage.mkdir(mode=0o700)
    used = set()
    pg_port, app_port, nginx_port = (fresh_port(used) for _ in range(3))
    check_monitoring(work, template, args.assets, env, app_port)
    ledger_id = str(uuid4())
    with database(pg, work, pg_port, env) as (service_file, pg_env), ExitStack() as stack:
        epoch = '0'
        if federation:
            from runtime import issuer

            epoch = stack.enter_context(issuer(work, sso, pg_env))
        handoff = identity_handoff(sso, site, args.assets, env, epoch)
        db_args = ('--psql', (pg / 'psql').resolve(), '--service-file', service_file, '--ledger-id', ledger_id)
        deploy(site, args.assets, env, 'install', 'laslog', '--root', website, '--handoff', handoff, *db_args,
               '--storage', storage, '--web-root', web, '--tls-cert', tls_cert, '--tls-key', tls_key,
               '--ledger-owner', LEDGER_OWNER)
        if 'LAS_CI_LOADED_IMAGE' in os.environ or 'LAS_CI_LOADED_JAR' in os.environ:
            run('match loaded image and extracted JAR', sys.executable, '-E', '-s', '-B',
                website / 'release/deploy/website.py', 'verify-image', '--id', os.environ['LAS_CI_LOADED_IMAGE'],
                '--tag', 'laslog:' + lock['laslog']['version'], '--jar-sha256', os.environ['LAS_CI_LOADED_JAR'],
                env=env, cwd=work)
        run('install deletion ledger', website / 'install-ledger', '--confirm', 'clean-install', env=env, cwd=work)
        run('prepare LASLOG site', website / 'prepare-site', env=env, cwd=work)
        run('publish static files', website / 'publish-static', env=env, cwd=work)
        facts['staticPublished'] = (web / 'index.html').is_file()
        require(facts['staticPublished'], 'published static site does not contain index.html')
        check_nginx(nginx, work, website, nginx_port, app_port, env)
        facts['nginxConfigTest'] = 'passed'

        deploy(site, args.assets, plugin_env, 'configure', 'plugin', '--root', plugin)
        credential = f'{uuid4()}.{secrets.token_urlsafe(32)}'
        deploy(site, args.assets, dict(plugin_env, LASLOG_GATEWAY_CREDENTIAL=credential), 'doctor', 'plugin', '--root', plugin)
        facts['stockPluginPreflight'] = 'passed'
        application(work, website, sso, plugin, pg_env, env, app_port, args, lock, facts, jvm)

        db_tool = website / 'release/deploy/database/laslog_db.py'
        output = run('verify stopped LASLOG databases', sys.executable, '-I', '-B', db_tool, 'recovery-check',
                     *db_args, '--expected-ledger-head', '0', env=env, cwd=db_tool.parents[2], capture=True)
        schema, ledger_format = lock['laslog']['schema'], lock['laslog']['ledger_format']
        require({f'BUSINESS=V{schema} TARGET=V{schema}', f'LEDGER_FORMAT={ledger_format} LEDGER_HEAD=0',
                 'BUSINESS_CHECKPOINT=0 REPLAY_PENDING=0', 'FLYWAY_PENDING=0'} <= set(output.splitlines()),
                'migration version, fresh ledger or replay checkpoint does not match the candidate')
        facts['database'] = {'schema': schema, 'ledgerFormat': ledger_format, 'ledgerHead': 0, 'replayCheckpoint': 0}
        registered = run('read persisted LASLOG volume identity', pg / 'psql', '-XAtw', '-v', 'ON_ERROR_STOP=1',
                         '-d', PROFILES[0][1], '-c', 'SELECT store_id FROM laslog.content_file_store WHERE singleton',
                         env=pg_env, cwd=work, timeout=5, capture=True)
    check_website_upgrade(work, website, site, args.assets, env, lock['laslog']['version'], registered)
    facts['configuration'] = {'handoff': True, 'monitoring': True, 'upgrade': True, 'failureProtection': True}
    return facts


def publish_report(path, facts):
    # Publish complete bytes atomically without clobbering another report.
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8') as temporary:
        json.dump({'status': 'passed', **facts}, temporary, indent=2)
        temporary.write('\n')
        temporary.flush()
        os.link(temporary.name, path)


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument('--assets', type=Path, required=True, help='absolute directory of pinned candidate assets')
    cli.add_argument('--report', type=Path, required=True, help='new absolute path for a successful redacted JSON report')
    cli.add_argument('--runtime', type=Path, help='optional absolute directory of pinned external runtime JARs')
    args = cli.parse_args()
    require(sys.platform == 'linux' and os.geteuid() and os.getegid(), 'run in ephemeral Linux with non-root UID and GID')
    if args.runtime:
        require({name for _, name in socket.if_nameindex()} == {'lo'},
                '--runtime requires a network namespace with only loopback (Docker --network none)')
    for directory in (args.assets, *([args.runtime] if args.runtime else [])):
        require(directory.is_absolute() and directory.is_dir(), 'asset and runtime directories must be absolute and exist')
    require(args.report.is_absolute() and args.report.parent.is_dir() and not args.report.exists()
            and not args.report.is_symlink(), 'report must be a new absolute file path in an existing directory')
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupt)
    lock = tomllib.loads((ROOT / 'versions/candidate.toml').read_text('utf-8'))
    with tempfile.TemporaryDirectory(prefix='lasdeploy-ci-') as directory:
        work = Path(directory).resolve()
        require(re.fullmatch(r'/[A-Za-z0-9_./-]+', str(work)) and not any((parent / '.git').exists() for parent in work.parents),
                'temporary directory must be outside Git and have an installer-compatible path')
        facts = verify(work, args, lock)
    publish_report(args.report, facts)
    print('LASDeploy installation verification passed; JSON report written.')


if __name__ == '__main__':
    try:
        main()
    except Failed as error:
        sys.exit(f'LASDeploy installation verification failed: {error}. No report published.')
    except (OSError, ValueError, KeyError, ImportError, subprocess.SubprocessError) as error:
        # Show the failing fixture stage without logging SQL, command arguments, secrets or callback URLs.
        import traceback
        frames = [f'{Path(frame.filename).name}:{frame.name}:{frame.lineno}'
                  for frame in traceback.extract_tb(error.__traceback__) if Path(frame.filename).parent == Path(__file__).parent]
        sys.exit(f'LASDeploy installation verification failed: {type(error).__name__} at {" / ".join(frames)}. No report published.')
