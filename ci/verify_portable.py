"""Check shipped documentation offline and exercise the portable launcher against the P5 combination."""
import argparse
from collections import Counter
from hashlib import file_digest
from http.client import HTTPException
import json
import os
from pathlib import Path
import posixpath
import re
import runpy
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from urllib.parse import unquote, urlsplit
from urllib.request import Request, build_opener
from zipfile import BadZipFile, ZipFile

CI_API_TOKEN = 'LASDEPLOY_CI_API_TOKEN'
TAG = 'las-set-533a4af407b4722b-652a6684d716'
ARCHIVE_SHA = '29006233c96393842d33adc0bde2eac0b4764da280b6d02d750708f7e78ce6f9'
OLD_JAR = 'LASVCPlugin-1.1.0-rc.1-stock-all.jar'
OLD_SHA = '9f881818f6dfb03c820645c3f703869f1ad9645410a2e2ea314723afaedd80b3'
OLD_CONFIG_SHA = '91c7c3959cfbe6ab5bae4cdfda08c1a71c865a44f9075b4afc282e2b4e4ea7d4'
JAR = 'LASVCPlugin-1.1.0-rc.2-stock-all.jar'
ASSETS = {
    'plugin': (JAR, 'c787f87a45516453f9fc4ae5b8ff5514567ddcb8c08961638e61c1d34d60a8c8'),
    'properties': ('gateway.properties.example', 'bd239fd0f4a24ee661e9402b5f8a04205b3a1e9c56c34dcd57c3344a373fa5d7'),
    'plugin_info': ('version.json', '7cfc83a26ef3d3d84f7999367e1e6e29800ba677ce9865601a68bb7599d83cc2'),
}
CONFIG = Path('plugins/lasvcplugin/gateway.properties')
ORIGIN = 'https://community.lasdeploy.test'
FENCE = re.compile(r'^\s*(`{3,}|~{3,})\s*(\S*)')
HEADING = re.compile(r'^ {0,3}#{1,6}\s+(.+?)(?:\s+#+)?\s*$')
LINK = re.compile(r'\]\(\s*(<[^>]+>|[^\s)]+)(?:\s+"[^"]*")?\s*\)')
CLI = re.compile(r'^(?:ld|python3? (?:-B )?(?:LASDeploy/|\./)?lasdeploy|[.][/\\]lasdeploy(?:\.exe)?)(?=\s|$)')


def fail(message):
    raise SystemExit(f'Portable acceptance failed: {message}')


def check(condition, message):
    if not condition:
        fail(message)


def read_guide(path):
    anchors, links, commands = set(), [], []
    headings = Counter()
    fence, language, pending = '', '', ''
    for number, line in enumerate(path.read_text('utf-8').splitlines(), 1):
        marker = FENCE.match(line)
        if marker and not fence:
            fence, language = marker.groups()
        elif fence:
            if marker and marker[1].startswith(fence) and not marker[2]:
                check(not pending, f'{path}:{number}: unfinished command continuation')
                fence = ''
            elif language in ('bash', 'sh', 'powershell'):
                line = line.strip()
                if not pending:
                    command = CLI.match(line)
                    if not command:
                        continue
                    start = number
                    line = line[command.end():].lstrip()
                if line.endswith('\\'):
                    pending += line[:-1] + ' '
                else:
                    commands.append((start, shlex.split(pending + line, comments=True)))
                    pending = ''
        else:
            anchors.update(re.findall(r'<a (?:name|id)="([^"]+)"', line))
            heading = HEADING.match(line)
            if heading:
                # The guides use GitHub heading IDs: drop punctuation, retain Unicode and hyphens.
                slug = re.sub(r'[^\w -]', '', heading[1].strip().lower()).replace(' ', '-')
                number_seen = headings[slug]
                anchor = f'{slug}-{number_seen}' if number_seen else slug
                while anchor in anchors:
                    number_seen += 1
                    anchor = f'{slug}-{number_seen}'
                headings[slug] = number_seen + 1
                anchors.add(anchor)
            links.extend((number, link.strip('<>')) for link in LINK.findall(re.sub(r'`[^`]*`', '', line)))
    check(not fence, f'{path}: unclosed code fence')
    return anchors, links, commands


def verify_docs(root, entry, command, work):
    # Load the parser from the checked delivery before bundle imports the checkout's modules.
    parser = runpy.run_path(str(entry))['parser']()
    from bundle import TOOLS, check_doc_delivery

    shipped = set(TOOLS) | {'versions/candidate.toml'}
    check_doc_delivery(name for name in shipped if (root / name).is_file())
    guides = {'README.md', *(path.relative_to(root).as_posix() for path in (root / 'docs').rglob('*.md'))}
    check(guides <= shipped, 'Guides missing from the distribution manifest: ' + ', '.join(sorted(guides - shipped)))
    parsed = {name: read_guide(root / name) for name in sorted(guides)}
    example = {}
    for name, (_, links, commands) in parsed.items():
        for line, link in links:
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(url.path))) if url.path else name
            check(target in shipped and (root / target).is_file(),
                  f'{name}:{line}: missing distributed link target: {link}')
            actual = root
            for part in target.split('/'):
                check(part in {child.name for child in actual.iterdir()}, f'{name}:{line}: wrong link casing: {link}')
                actual /= part
            if url.fragment:
                check(target in parsed and unquote(url.fragment) in parsed[target][0], f'{name}:{line}: missing section: {link}')
        for line, args in commands:
            try:
                options = parser.parse_args(args)
            except SystemExit as error:
                if error.code:
                    fail(f'{name}:{line}: invalid LASDeploy example: {shlex.join(args)}')
                continue  # --help exits without running any tool action.
            if name == 'docs/configuration.md' and options.command in ('init', 'validate'):
                check(options.site is None and options.command not in example and
                      (options.command != 'validate' or options.site_only),
                      f'{name}:{line}: expect one example per command using the current directory and site-only validation')
                example[options.command] = args
    check(list(example) == ['init', 'validate'], 'Configuration guide must show init followed by validate --site-only')
    run = cli(command, work / 'docs', offline=True)
    run('Initialize site using the configuration guide', *example['init'])
    run('Validate the resulting site using the configuration guide', *example['validate'], expect='站点配置有效')


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def contents(root):
    return {p.relative_to(root).as_posix(): None if p.is_dir() else digest(p) for p in root.rglob('*')}


def cli(command, cwd, *, offline=False, api_token=None):
    cwd.mkdir()
    env = {**os.environ, 'LASDEPLOY_HOME': str(cwd / 'home')}
    if offline:
        env = {k: v for k, v in env.items() if not k.lower().endswith('_proxy')}
        env.update(http_proxy='http://127.0.0.1:1', https_proxy='http://127.0.0.1:1', no_proxy='')

    def invoke(label, *args, expect='', fails=False, use_api_token=False, **overrides):
        child_env = {**env, **overrides}
        if use_api_token and api_token:
            child_env[CI_API_TOKEN] = api_token
        try:
            result = subprocess.run([*command, *args], cwd=cwd, env=child_env, timeout=240,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except (OSError, subprocess.TimeoutExpired):
            fail(f'{label}: could not launch or timed out')
        if 'GitHub 公共 API 限流'.encode() in result.stdout:
            fail(f'{label}: GitHub API rate limit reached')
        if 'GitHub 制品下载限流'.encode() in result.stdout:
            fail(f'{label}: GitHub release asset download rate limit reached')
        if '无法从 GitHub 读取'.encode() in result.stdout:
            fail(f'{label}: GitHub network or TLS failure')
        check((result.returncode == 1 if fails else result.returncode == 0) and expect.encode() in result.stdout,
              f'{label}: unexpected result (exit {result.returncode})')
        return result.stdout

    return invoke


def properties(path):
    pairs = [line.split('=', 1) for line in path.read_text('utf-8').splitlines()
             if line.strip() and not line.lstrip().startswith(('#', '!'))]
    values = dict(pairs)
    check(len(values) == len(pairs), 'Gateway configuration contains duplicate settings')
    return values


def configure(run, assets, site, root):
    check(contents(assets) == dict(ASSETS.values()), 'Incorrect plugin-only artifact set or published digest')
    run('Configure plugin', '--assets', assets, '--site', site, 'configure', 'plugin', '--root', root)
    stamp = json.loads((root / 'installation.json').read_bytes())
    values = properties(root / CONFIG)
    check(stamp['role'] == 'plugin' and stamp['versions'] == {'plugin': '1.1.0-rc.2'}
          and stamp['sha256'] == {key: sha for key, (_, sha) in ASSETS.items()}
          and digest(root / 'plugins' / JAR) == ASSETS['plugin'][1], 'Incorrect configured plugin version or provenance')
    expected = {'format': '1', 'backend-uri': ORIGIN + '/api/v1/gateway/', 'confirmation-origin': ORIGIN,
                'allow-loopback-http': 'false', 'credential-environment': 'LASLOG_GATEWAY_CREDENTIAL',
                'waiting-server': 'ci-lobby', 'journal-directory': 'journal'}
    check(all(values.get(k) == v for k, v in expected.items()) and (root / CONFIG.parent / 'journal').is_dir(),
          'Incorrect generated gateway settings or missing journal')
    return values


def update(run, assets, work, values):
    source, output = work / 'external', work / 'prepared'
    config = source / CONFIG
    journal = config.parent / 'operator-journal'
    journal.mkdir(parents=True)
    # RC1 has no standalone CLI. Start with its actual template; the target JAR owns preflight.
    release = 'https://github.com/LazyAlienServer/LASVCPlugin/releases/download/v1.1.0-rc.1/'
    template = work / 'gateway.properties.example'
    for path, sha in ((source / 'plugins' / OLD_JAR, OLD_SHA), (template, OLD_CONFIG_SHA)):
        try:
            with build_opener().open(Request(release + path.name, headers={'User-Agent': 'LASDeploy-CI'}),
                                     timeout=60) as stream, path.open('xb') as target:
                shutil.copyfileobj(stream, target)
        except (OSError, HTTPException):
            fail(f'Could not download {path.name} from the previous plugin release')
        check(digest(path) == sha, f'Previous {path.name} does not match its release pin')
    settings = properties(template)
    for key, value in settings.items():
        if '<' in value:
            settings[key] = values[key]
    settings.update({'waiting-server': 'operator-lobby', 'credential-environment': 'OPERATOR_GATEWAY_CREDENTIAL',
                     'journal-directory': journal.name, 'maximum-waiting': 'PT90S'})
    original = ''.join(f'{k}={v}\n' for k, v in settings.items())
    config.write_text(original, encoding='utf-8', newline='\n')
    (journal / 'preserve').write_bytes(b'acceptance journal sentinel\n')
    journal_before = contents(journal)
    listing = run('List before external upgrade', 'list')
    check(str(source).encode() not in listing, 'External instance unexpectedly registered')
    args = ('--assets', assets, 'update', 'plugin', '--root', source, '--output', output)
    before = contents(source)
    run('Unconfirmed update', *args, expect='未保留候选或备份')
    check(not output.exists() and contents(source) == before, 'Unconfirmed update changed the instance or retained output')
    bad = original.replace(f"maximum-waiting={settings['maximum-waiting']}\n", 'maximum-waiting=invalid\n')
    config.write_text(bad, encoding='utf-8', newline='\n')
    invalid = contents(source)
    run('Reject invalid gateway in Java preflight', *args, '--confirm', 'prepare', fails=True, expect='离线预检未通过')
    check(not output.exists() and contents(source) == invalid, 'Failed preflight changed the instance or retained output')
    config.write_text(original, encoding='utf-8', newline='\n')
    run('Prepare RC1 to RC2 update', *args, '--confirm', 'prepare')
    path = CONFIG.as_posix()
    directories = {'plugins': None, CONFIG.parent.as_posix(): None}
    check(contents(source) == before, 'Prepared update changed the original plugin, settings or journal')
    candidate = output / 'candidate'
    check({p.relative_to(candidate).as_posix() for p in candidate.rglob('*')} == {*directories, path, 'plugins/' + JAR}
          and digest(candidate / 'plugins' / JAR) == ASSETS['plugin'][1] and properties(candidate / CONFIG) == settings,
          'Candidate changed settings or staged unexpected files')
    check(contents(output / 'backup') == {**directories, path: before[path]}, 'Incorrect original configuration backup')
    record = json.loads((output / 'prepared.json').read_bytes())
    check(record['source'] == str(source) and record['role'] == 'plugin' and record['from'] == {'plugin': '1.1.0-rc.1'}
          and record['versions'] == {'plugin': '1.1.0-rc.2'} and record['backup'] == {path: before[path]},
          'Prepared receipt does not describe the verified update')

    confirm = ('confirm-update', 'plugin', '--output', output)
    prepared = contents(output)
    run('Reject confirmation before switch', *confirm, '--confirm', 'switched', fails=True)
    check(run('List after rejected confirmation', 'list') == listing and contents(source) == before,
          'Rejected confirmation changed the listing or original instance')
    (source / 'plugins' / OLD_JAR).unlink()
    shutil.copyfile(candidate / 'plugins' / JAR, source / 'plugins' / JAR)
    shutil.copyfile(candidate / CONFIG, config)
    switched = contents(source)
    run('Cancel confirmation without explicit acknowledgement', *confirm)
    check(run('List after cancelled confirmation', 'list') == listing and contents(source) == switched,
          'Cancelled confirmation registered or changed the switched instance')
    run('Confirm switched plugin', *confirm, '--confirm', 'switched')
    run('List confirmed plugin', 'list', expect=f'plugin 1.1.0-rc.2 · {source}')
    update_status = run('Check confirmed plugin for updates', 'check-update', 'plugin',
                        expect='plugin 1.1.0-rc.2：', use_api_token=True)
    check(str(source).encode() in update_status, 'Confirmed instance not included in update check')
    repeated = work / 'prepared-again'
    run('Reject replay of an already confirmed update', *confirm, '--confirm', 'switched', fails=True)
    run('Prepare another upgrade at the same version', *args[:-1], repeated, '--same-version', '--confirm', 'prepare')
    repeat_record = json.loads((repeated / 'prepared.json').read_bytes())
    check(repeat_record['from'] == repeat_record['versions'] == {'plugin': '1.1.0-rc.2'},
          'Repeated preparation did not start from the confirmed version')
    check(contents(journal) == journal_before and contents(source) == switched and contents(output) == prepared,
          'Confirmation or repeated preparation changed the journal, switched instance, or prepared output')


def verify(launcher, archive, work, *, api_token=None):
    smoke = cli((launcher,), work / 'smoke')
    smoke('Self-contained launcher help', '--help', expect='usage:', PATH='')
    smoke('Initialize blank site', 'init', '--sso-domain', 'login.lasdeploy.test', '--laslog-domain', 'community.lasdeploy.test')
    smoke('Validate public site without assets', 'validate', '--site-only', expect='站点配置有效')
    site = work / 'smoke/site.toml'
    data = tomllib.loads(site.read_text('utf-8'))
    data['minecraft'].update(enabled=True, waiting_server='ci-lobby')
    site.write_text('\n'.join(f'[{section}]\n' + ''.join(f'{k} = {json.dumps(v, ensure_ascii=False)}\n' for k, v in fields.items())
                              for section, fields in data.items()), encoding='utf-8')
    online = cli((launcher,), work / 'online', api_token=api_token)
    assets = work / 'online-assets'
    online('Download official plugin-only combination', '--assets', assets, 'download', 'plugin', '--tag', TAG,
           use_api_token=True)
    root = work / 'configured'
    values = configure(online, assets, site, root)
    installed = contents(root)
    online('Check for updates to the installed plugin', 'check-update', 'plugin',
           expect='plugin 1.1.0-rc.2：', use_api_token=True)
    check(contents(root) == installed, 'Checking for updates modified the installed plugin')
    update(online, assets, work, values)
    if archive is not None:
        offline = cli((launcher,), work / 'offline', offline=True)
        assets, rejected = work / 'offline-assets', work / 'rejected-assets'
        offline('Reject wrong offline archive digest', '--assets', rejected, 'import', 'plugin', archive,
                '--sha256', '0' * 64, fails=True, expect='SHA-256 不符')
        check(not rejected.exists() and not (work / 'offline/home').exists(), 'Wrong digest retained artifacts or trust state')
        offline('Import plugin offline', '--assets', assets, 'import', 'plugin', archive, '--sha256', ARCHIVE_SHA)
        configure(offline, assets, site, work / 'offline-configured')
        if sys.platform == 'linux':
            legacy = cli((launcher,), work / 'legacy', offline=True)
            assets, root = work / 'legacy-assets', work / 'legacy-root'
            legacy('Import legacy LASLOG offline', '--assets', assets, 'import', 'laslog', archive, '--sha256', ARCHIVE_SHA)
            legacy('Direct legacy LASLOG users to the old installer', '--assets', assets, 'configure', 'laslog',
                   '--root', root, fails=True, expect='https://github.com/LazyAlienServer/LASDeploy/releases/tag/' + TAG)
            check(not root.exists(), 'Legacy website configuration created an installation root')


if __name__ == '__main__':
    # Do not leave the credential in the environment seen by runpy or by default child processes.
    api_token = os.environ.pop(CI_API_TOKEN, None)
    # Parsing a documented --help prints localized text to the runner's redirected output.
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--launcher', type=Path, help='unpacked launcher under a path containing spaces')
    parser.add_argument('--archive', type=Path, help='offline ZIP: check guide inventory with --docs-only; otherwise use the published P5 ZIP')
    parser.add_argument('--docs-only', action='store_true', help='check source docs, or unpacked docs with --launcher')
    args = parser.parse_args()
    if not args.docs_only and args.launcher is None:
        parser.error('use --docs-only or specify --launcher for full acceptance')
    try:
        launcher = args.launcher.resolve(strict=True) if args.launcher is not None else None
        archive = args.archive.resolve(strict=True) if args.archive is not None else None
        if launcher:
            check(launcher.is_file() and ' ' in str(launcher), '--launcher must name an unpacked launcher on a path with spaces')
            root, entry, command = launcher.parent, launcher.with_name('lasdeploy.py'), (launcher,)
        else:
            root = Path(__file__).resolve().parents[1]
            entry = root / 'lasdeploy'
            command = (sys.executable, '-E', '-s', '-B', '-X', 'utf8', entry)
        with TemporaryDirectory(prefix='lasdeploy-ci-', dir='/tmp' if sys.platform == 'linux' else None) as tmp:
            work = Path(tmp).resolve()
            check(not any((p / '.git').exists() for p in (work, *work.parents)), 'Temporary directory must be outside Git')
            verify_docs(root, entry, command, work)
            if not args.docs_only:
                verify(launcher, archive, work, api_token=api_token)
            elif archive is not None:
                from bundle import check_doc_delivery

                with ZipFile(archive) as bundle:
                    check_doc_delivery(bundle.namelist(), prefix='LASDeploy/')
    except (OSError, ValueError, KeyError, TypeError, BadZipFile) as error:
        fail(str(error))
    print('Documentation verification passed.' if args.docs_only else 'Portable delivery acceptance passed.')
