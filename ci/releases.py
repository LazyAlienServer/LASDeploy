"""Resolve only the three public LAS Releases. No component builds, credentials or floating install URLs."""
import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from catalog import LOCK, ROOT, verified
from common import digest, require

REPOS = {'sso': 'LASSO', 'laslog': 'LASLOG', 'plugin': 'LASVCPlugin'}
NUMBER = r'(0|[1-9][0-9]*)'
VERSION = re.compile(rf'v{NUMBER}\.{NUMBER}\.{NUMBER}(?:-rc\.{NUMBER})?')
HELPERS = {'prepare': 'sso_rc3_prepare.py', 'registration': 'laslog_registration.py'}
VELOCITY = 'velocity-4.1.0-22.jar'
LIMBO = 'limboapi-1.1.27-SNAPSHOT.jar'


def order(tag):
    match = VERSION.fullmatch(tag)
    require(match, 'Expected vX.Y.Z or vX.Y.Z-rc.N')
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), rc is None, int(rc or 0)


def api(role, path):
    url = f'https://api.github.com/repos/LazyAlienServer/{REPOS[role]}/{path}'
    request = Request(url, headers={'User-Agent': 'LASDeploy-release-check'})
    if token := os.environ.get('GH_TOKEN'):
        request.add_unredirected_header('Authorization', 'Bearer ' + token)
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code in (403, 429) and error.headers.get('X-RateLimit-Remaining') == '0':
            raise SystemExit('GitHub API quota exhausted. Use the read-only Actions token or wait for reset. No update.') from None
        raise


def newest(role, current, allow_rc):
    best = 'v' + current
    for page in range(1, 101):
        rows = api(role, f'releases?per_page=100&page={page}')
        for row in rows:
            tag = row['tag_name']
            if not row['draft'] and row['published_at'] and VERSION.fullmatch(tag):
                require(row['prerelease'] == ('-rc.' in tag), f'{role}: contradictory release channel')
                if (allow_rc or not row['prerelease']) and order(tag) > order(best):
                    best = tag
        if len(rows) < 100:
            return best[1:]
    raise ValueError('Release listing too large; refusing incomplete discovery')


def download(entry, directory):
    path = directory / entry['file']
    with urlopen(Request(entry['url'], headers={'User-Agent': 'LASDeploy/1 (https://github.com/LazyAlienServer)'}),
                 timeout=120) as response, path.open('xb') as out:
        require(response.geturl().startswith('https://'), 'Insecure artifact redirect')
        shutil.copyfileobj(response, out)
    require(digest(path) == entry['sha256'], f'SHA-256 mismatch: {path.name}')
    return path


class Published:
    def __init__(self, role, version, temp):
        tag = 'v' + version
        order(tag)
        self.base = f'https://github.com/LazyAlienServer/{REPOS[role]}/releases/download/{tag}/'
        row = api(role, 'releases/tags/' + tag)
        require(row['tag_name'] == tag and row['published_at'] and not row['draft']
                and row['prerelease'] == ('-rc.' in tag), f'{role}: not a published {tag}')
        target = api(role, 'git/ref/tags/' + tag)['object']
        while target['type'] == 'tag':
            target = api(role, 'git/tags/' + target['sha'])['object']
        require(target['type'] == 'commit', 'Tag does not point to a commit')
        self.commit = target['sha']
        require(re.fullmatch('[0-9a-f]{40}', self.commit), 'Invalid tag commit')
        self.assets = {a['name']: a for a in row['assets']}
        require(len(self.assets) == len(row['assets']), 'Duplicate asset names')
        self.temp = temp / (role + '-' + version)
        self.temp.mkdir()
        sums = download(self.entry('SHA256SUMS'), self.temp).read_text('ascii')
        self.sums = {}
        for line in sums.splitlines():
            match = re.fullmatch(r'([0-9a-f]{64})  ([a-zA-Z0-9][a-zA-Z0-9._-]*)', line)
            require(match and match[2] not in self.sums, 'Malformed/duplicate checksum line')
            self.sums[match[2]] = match[1]
        for name in self.sums:
            self.entry(name)
        if role == 'sso':
            name = f'verification-{version}.json'
            self.verification = self.entry(name)
            self.receipt = json.loads(download(self.verification, self.temp).read_bytes())
            proof = self.receipt['candidateSet']['LASSSO']
            require(self.receipt['component'] == 'LASSSO' and proof['tag'] == tag
                    and proof['sourceCommit'] == self.commit and proof['conclusion'] == 'success',
                    'Unverified SSO release')
        else:
            self.receipt = receipt = json.loads(download(self.entry('release.json'), self.temp).read_bytes())
            require(receipt['component'] == REPOS[role] and receipt['version'] == version
                    and receipt['commit'] == self.commit and re.fullmatch('[1-9][0-9]*', receipt['runId']),
                    f'{role}: provenance does not match tag')

    def entry(self, name):
        asset = self.assets[name]
        url = self.base + name
        checksum = (asset['digest'] or '').removeprefix('sha256:')
        require(asset['state'] == 'uploaded' and asset['browser_download_url'] == url and asset['size'] > 0
                and re.fullmatch('[a-f0-9]{64}', checksum) and asset['digest'] == 'sha256:' + checksum
                and (name == 'SHA256SUMS' or self.sums.get(name) == checksum), f'Unverified asset: {name}')
        return dict(file=name, url=url, sha256=checksum)


def prepare_helpers(assets, manifest, folder):
    for role, name in HELPERS.items():
        source = ROOT / 'ci/helpers' / name
        target = folder / name
        if role == 'prepare':
            # The extracted-package verifier must pin the manifest before executing package-supplied code.
            text, count = re.subn(r'^MANIFEST_SHA256 = "[a-f0-9]{64}"$', f'MANIFEST_SHA256 = "{manifest}"',
                                  source.read_text('utf-8'), flags=re.M)
            require(count == 1, 'Unknown SSO helper format')
            target.write_text(text, encoding='utf-8', newline='\n')
        else:
            # Hash the repository's LF bytes even when a Windows checkout uses CRLF.
            target.write_bytes(source.read_bytes().replace(b'\r\n', b'\n'))
        assets[role] = dict(file=name, sha256=digest(target))


def resolve(versions, folder):
    lock = copy.deepcopy(LOCK)
    sso, log, plugin = (versions[key] for key in REPOS)
    lock['assets'] = assets = {}
    with TemporaryDirectory() as temporary:
        temp = Path(temporary)
        identity = Published('sso', sso, temp)
        website = Published('laslog', log, temp)
        proxy = Published('plugin', plugin, temp)
        assets['sso'] = identity.entry(f'las-sso-{sso}.zip')
        assets['laslog'] = website.entry(f'laslog-{log}.zip')
        assets['image'] = website.entry(f'laslog-{log}.tar.gz')
        assets['web'] = website.entry(f'laslog-web-{log}.zip')
        assets['plugin'] = proxy.entry(f'LASVCPlugin-{plugin}-stock-all.jar')
        assets['properties'] = proxy.entry('gateway.properties.example')
        assets['plugin_info'] = proxy.entry('version.json')
        # A legacy site must stay on its matching installer, never become a new recommendation.
        import website as site_tool
        website_zip = download(assets['laslog'], folder)
        site_tool.description(website_zip)
        with ZipFile(website_zip) as bundle:
            meta = json.loads(bundle.read('provenance/release.json'))
        require(all(meta.get(key) == website.receipt[key] for key in ('component', 'commit', 'version', 'runId')),
                'LASLOG ZIP and publication receipt are from different runs')
        sdk = meta['starterVersion']
        sdk_release = identity if sdk == sso else Published('sso', sdk, temp)
        assets['sdk'] = sdk_release.entry(f'las-sso-sdk-{sdk}.zip')
        require(all(release.receipt['assets'][assets[key]['file']] == assets[key]['sha256']
                    for key, release in (('sso', identity), ('sdk', sdk_release))), 'Unverified identity ZIP')
        image = download(website.entry(f'laslog-{log}.image-id'), website.temp).read_text('ascii').strip()
        require(re.fullmatch('sha256:[0-9a-f]{64}', image), 'Invalid LASLOG image ID')
        lock['laslog'].update(version=log, commit=website.commit, schema=meta['schemaVersion'], image_id=image)
        lock['plugin'].update(version=plugin, commit=proxy.commit)
        with ZipFile(download(assets['sso'], folder)) as bundle:
            manifest = bundle.read(f'{sso}/provenance/release-manifest.json')
            migrations = json.loads(bundle.read(f'{sso}/database/migration-manifest.json'))['migrations']
        proof = identity.receipt['verification']['docker']
        require(proof['verifiedFromExtractedManifest'] and re.fullmatch('sha256:[a-f0-9]{64}', proof['imageId']),
                'Unverified identity image')
        lock['sso'].update(version=sso, commit=identity.commit, schema=len(migrations), sdk=sdk,
                           starter_sha256=meta['starterSha256'], reviewed_image=proof['imageId'],
                           verification=identity.verification['url'], verification_sha256=identity.verification['sha256'])
        prepare_helpers(assets, hashlib.sha256(manifest).hexdigest(), folder)
        for key in ('sdk', 'image', 'web', 'plugin', 'properties', 'plugin_info'):
            download(assets[key], folder)
    for role, version in versions.items():
        if version == LOCK[role]['version'] and 'url' in LOCK['assets'][role]:
            require(lock[role]['commit'] == LOCK[role]['commit'], f'{role}: tag moved')
            if role == 'sso':
                require(lock[role]['verification_sha256'] == LOCK[role]['verification_sha256'], 'SSO evidence changed')
    for key, entry in LOCK['assets'].items():
        if 'url' in entry and entry['url'] == assets[key]['url']:
            require(entry['sha256'] == assets[key]['sha256'], f'{key}: published bytes changed')
    lock.update(channel='release-candidate', production_approved=False, acceptance=[],
                not_verified=['production-deployment', 'paper-transfer', 'production-restore'])
    lock['suite'] = 'set-' + hashlib.sha256(json.dumps(assets, sort_keys=True).encode()).hexdigest()[:16]
    verified(folder, lock=lock)
    return lock


def serialize(lock):
    lines = []

    def table(prefix, values):
        if prefix:
            lines.append(f'\n[{prefix}]')
        for key, value in values.items():
            if not isinstance(value, dict):
                lines.append(f'{key} = {json.dumps(value)}')
        for key, value in values.items():
            if isinstance(value, dict):
                table(f'{prefix}.{key}' if prefix else key, value)

    table('', lock)
    return '\n'.join(lines) + '\n'


def runtime_inputs(directory):
    directory.mkdir()
    config = LOCK['runtime']
    sha = config['velocity_sha256']
    download(dict(file=VELOCITY, sha256=sha, url=f'https://fill-data.papermc.io/v1/objects/{sha}/{VELOCITY}'), directory)
    download(dict(file=LIMBO, sha256=config['limbo_sha256'], url=config['limbo_url']), directory)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest='mode', required=True)
    update = commands.add_parser('discover')
    update.add_argument('--component', choices=['all', *REPOS], default='all')
    update.add_argument('--include-rc', action='store_true')
    update.add_argument('--output', type=Path, required=True)
    fetch = commands.add_parser('fetch')
    fetch.add_argument('--assets', required=True, type=Path)
    fetch.add_argument('--runtime', type=Path)
    args = cli.parse_args()
    versions = {key: LOCK[key]['version'] for key in REPOS}
    if args.mode == 'discover':
        require(not args.output.exists(), 'Output already exists')
        local = LOCK['channel'] == 'local-candidate'
        for role, version in versions.items():
            if args.component in ('all', role):
                versions[role] = newest(role, version, args.include_rc or '-rc.' in version)
        if local:
            for role in ('laslog', 'plugin'):
                if versions[role] == LOCK[role]['version']:
                    rows = api(role, 'releases?per_page=100')
                    if not any(not row['draft'] and row['published_at'] and row['tag_name'] == 'v' + versions[role]
                               for row in rows):
                        print(f'Waiting for first public {role} {versions[role]} or newer; no downgrade.')
                        return
        elif all(versions[key] == LOCK[key]['version'] for key in REPOS):
            print('No newer releases.')
            return
        with TemporaryDirectory() as folder:
            proposal = resolve(versions, Path(folder))
        args.output.write_text(serialize(proposal), encoding='utf-8', newline='\n')
        print('Proposed:', versions)
    else:
        require(LOCK['channel'] == 'release-candidate', 'Local-only P4 assets cannot be promoted')
        args.assets.mkdir()
        require(resolve(versions, args.assets) == LOCK, 'Published provenance or lock changed; do not promote')
        if args.runtime:
            runtime_inputs(args.runtime)


if __name__ == '__main__':
    main()
