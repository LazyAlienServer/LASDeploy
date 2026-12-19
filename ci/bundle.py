"""Build the offline ZIP from installed bytes. Only a fully exercised public set can be recommended."""
import argparse
import copy
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from releases import LOCK, REPOS, ROOT, digest, require, serialize, verified

# Do not traverse the checkout: a runner's site, secrets, CI helpers and untracked files must never ship.
TOOLS = ('README.md', 'docs/installation.md', 'docs/configuration.md', 'docs/operations.md', 'docs/releasing.md',
         'lasdeploy', 'config/site.example.toml', 'scripts/catalog.py', 'scripts/common.py',
         'scripts/identity.py', 'scripts/monitoring.py', 'scripts/operations.py', 'scripts/plugin.py',
         'scripts/settings.py', 'scripts/website.py', 'scripts/descriptor.py', 'scripts/library.py',
         'scripts/distribution.py', 'scripts/wizard.py', 'scripts/role_forms.py',
         'scripts/access.py', 'scripts/updates.py', 'scripts/migration.py',
         'ci/helpers/sso_rc3_prepare.py', 'ci/helpers/laslog_registration.py')
CORE = ('https', 'gatewayDiscovery', 'chromium', 'oidc', 'independentSessions', 'revocationAck', 'logout')
DOC_INPUTS = {'README.md', 'docs/installation.md', 'docs/configuration.md', 'docs/operations.md', 'docs/releasing.md',
              'config/site.example.toml', 'versions/candidate.toml'}


def check_doc_delivery(names, prefix=''):
    guides = DOC_INPUTS | {name for name in TOOLS if name.endswith('.md')}
    missing = {prefix + name for name in guides}.difference(names)
    require(not missing, 'Missing distributed documentation inputs: ' + ', '.join(sorted(missing)))


def package(assets, report, output):
    files = verified(assets)
    facts = json.loads(report.read_bytes())
    versions = {key: LOCK[key]['version'] for key in REPOS}
    require(facts['status'] == 'passed' and facts['suite'] == LOCK['suite'] and facts['components'] == versions
            and facts['inputSha256'] == digest(ROOT / 'versions/candidate.toml')
            and facts['laslogLivenessAndReadiness'] == 'UP' and facts['staticPublished'] is True
            and facts['database']['schema'] == LOCK['laslog']['schema'] and facts['database']['ledgerHead'] == 0
            and facts['nginxConfigTest'] == facts['stockPluginPreflight'] == 'passed', 'Missing installation proof')
    require(all(facts.get('configuration', {}).get(key) is True
                for key in ('handoff', 'monitoring', 'upgrade', 'failureProtection')),
            'Missing configuration or upgrade proof')
    local = LOCK['channel'] == 'local-candidate'
    require(local or (LOCK['channel'] == 'release-candidate'
                      and all(facts['runtime'].get(key) is True for key in CORE)),
            'Offline preflight alone cannot produce a recommendation')
    lock = copy.deepcopy(LOCK)
    if not local:
        lock.update(channel='recommended', acceptance=['clean-install', 'postgres-recovery-check', *CORE])
    text = serialize(lock).encode()
    output.mkdir()
    (output / ('candidate.toml' if local else 'recommended.toml')).write_bytes(text)
    (output / 'acceptance.json').write_bytes(report.read_bytes())
    archive = output / f"LASDeploy-{lock['suite']}-offline.zip"
    with ZipFile(archive, 'x') as bundle:
        for name in TOOLS:
            source = ROOT / name
            require(source.is_file() and source.resolve() == source, 'Unsafe distribution input')
            bundle.write(source, 'LASDeploy/' + name, compress_type=ZIP_DEFLATED)
        bundle.writestr('LASDeploy/versions/candidate.toml', text)
        bundle.write(report, 'acceptance.json')
        for path in files.values():
            bundle.write(path, 'artifacts/' + path.name, compress_type=ZIP_STORED)
    with ZipFile(archive) as bundle:
        names = bundle.namelist()
        require(bundle.testzip() is None and len(names) == len(TOOLS) + 2 + len(files), 'Incomplete offline ZIP')
        check_doc_delivery(names, prefix='LASDeploy/')
    sums = ''.join(f'{digest(p)}  {p.name}\n' for p in sorted(output.iterdir()))
    (output / 'SHA256SUMS').write_text(sums, encoding='ascii', newline='\n')
    print(archive.name, lock['channel'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('assets', 'report', 'output'):
        cli.add_argument('--' + name, required=True, type=Path)
    package(**vars(cli.parse_args()))
