"""Build the offline ZIP from installed bytes. Only a fully exercised public set can be recommended."""
import argparse
import copy
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from releases import LOCK, REPOS, ROOT, digest, require, serialize, verified
from distribution import ORG, is_prerelease, parse_acceptance, validate_lock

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


def _release_notes(lock, facts, archive):
    validate_lock(lock)
    runtime = lock['runtime']
    postgres = facts.get('postgres')
    require(isinstance(postgres, str) and re.fullmatch(r'[0-9]{1,3}\.[0-9]{1,3}', postgres)
            and postgres == runtime.get('postgres') and facts.get('laslogJava') == runtime['java']
            and facts.get('stockPluginJava') == runtime['velocity_java'], 'Release notes do not match the tested runtimes')

    def release(role, version):
        return f'[{version}](https://github.com/{ORG}/{REPOS[role]}/releases/tag/v{version})'

    log, sso, plugin = (lock[key] for key in ('laslog', 'sso', 'plugin'))
    rc = is_prerelease(lock)
    lines = [
        '按同一套已验收的组件取件，准备新站或演练升级。组件组合不是便携工具发行，不会自动切换站点。',
        '',
        '> ⚠️ 这是预发布组合（RC），不代表生产部署获批。' if rc else '> 推荐组合不代表生产部署获批。',
        '', '## 📦 组件与兼容性', '',
        '| 组件 | 锁定版本 |', '| --- | --- |',
        f"| LASLOG | {release('laslog', log['version'])} · 主机 JAR 用 Java {runtime['java']} · V{log['schema']}、台账格式 {log['ledger_format']} |",
        f"| LAS SSO / SDK | {release('sso', sso['version'])} / {release('sso', sso['sdk'])} |",
        f"| LASVCPlugin stock（可选） | {release('plugin', plugin['version'])} · Velocity 用 Java {runtime['velocity_java']} |",
        f'| 数据库 | PostgreSQL 与原版 `psql` {postgres} |',
        '', '## 📥 下载与核验', '',
        f'- **离线安装：**下载 [{archive}][offline-zip] 和本页 [SHA256SUMS][checksums]。先按官方附件摘要核对清单，再用它核验原始文件；不要用源码归档或其他批次替代。',
        '- **核对组件或审查验收：**下载同批 [recommended.toml][recommended-lock] 与 [acceptance.json][acceptance-report]，用同一清单核验。仅需便携启动器时，另取对应平台的工具发行及其独立清单。',
    ]
    if rc:
        lines.append('- 使用本预发布时，请明确允许 RC 或指定完整组合标签；默认只选择稳定组合。')
    lines += [
        '', '## 🚀 安装与升级', '',
        '- [组合安装指南][installation]说明工具和主机要求。新站仅在目标包提供入口且明确获准时才可预配空库；预配不初始化台账、不迁移业务库。',
        '- 已有站点不重新初始化。按上表目标组件的发行及随包手册核对起点、迁移和回退；先停写，配对保全业务库与私有卷，独立保全最新台账，不以启动代替所需迁移。',
        '', '## 🔎 验收范围', '',
        '隔离验收包括干净安装、PostgreSQL 恢复检查、同版本配置准备与拒绝检查、HTTPS、Chromium 登录、独立会话、撤销确认、退出、stock 插件预检和网关发现。',
    ]
    if facts.get('identityHandoff') == 'synthetic-offline':
        lines.append('身份交接使用合成数据。')
    lines += [
        '验收不证明实际游戏、跨版本业务数据迁移或生产部署与恢复；具体记录以 [acceptance.json][acceptance-report] 为准。',
        '', '<!-- LASDEPLOY_RELEASE_FOOTER -->',
    ]
    return '\n'.join(lines) + '\n'


def package(assets, report, output):
    report_bytes = report.read_bytes()
    local = LOCK['channel'] == 'local-candidate'
    require(local or LOCK['channel'] == 'release-candidate',
            'Offline preflight alone cannot produce a recommendation')
    lock = copy.deepcopy(LOCK)
    if local:
        facts = json.loads(report_bytes)
        versions = {key: lock[key]['version'] for key in REPOS}
        require(facts['status'] == 'passed' and facts['suite'] == lock['suite'] and facts['components'] == versions
                and facts['laslogLivenessAndReadiness'] == 'UP' and facts['staticPublished'] is True
                and facts['database']['schema'] == lock['laslog']['schema'] and facts['database']['ledgerHead'] == 0
                and facts['nginxConfigTest'] == facts['stockPluginPreflight'] == 'passed', 'Missing installation proof')
    else:
        lock.update(channel='recommended', acceptance=['clean-install', 'postgres-recovery-check', *CORE])
        facts = parse_acceptance(report_bytes, lock)
    require(facts['inputSha256'] == digest(ROOT / 'versions/candidate.toml'),
            'Acceptance does not match the candidate lock bytes')
    require(all(facts.get('configuration', {}).get(key) is True
                for key in ('handoff', 'monitoring', 'upgrade', 'failureProtection')),
            'Missing configuration or upgrade proof')
    archive = output / f"LASDeploy-{lock['suite']}-offline.zip"
    notes = b''
    if not local:
        notes = _release_notes(lock, facts, archive.name).encode('utf-8')
        require(len(notes) <= 16 * 1024, 'Combination release notes are too large')
    files = verified(assets)
    text = serialize(lock).encode()
    output.mkdir()
    lock_path = output / ('candidate.toml' if local else 'recommended.toml')
    report_path = output / 'acceptance.json'
    lock_path.write_bytes(text)
    report_path.write_bytes(report_bytes)
    with ZipFile(archive, 'x') as bundle:
        for name in TOOLS:
            source = ROOT / name
            require(source.is_file() and source.resolve() == source, 'Unsafe distribution input')
            bundle.write(source, 'LASDeploy/' + name, compress_type=ZIP_DEFLATED)
        bundle.writestr('LASDeploy/versions/candidate.toml', text)
        bundle.writestr('acceptance.json', report_bytes)
        for path in files.values():
            bundle.write(path, 'artifacts/' + path.name, compress_type=ZIP_STORED)
    with ZipFile(archive) as bundle:
        names = bundle.namelist()
        require(bundle.testzip() is None and len(names) == len(TOOLS) + 2 + len(files), 'Incomplete offline ZIP')
        check_doc_delivery(names, prefix='LASDeploy/')
    # The public checksum order is fixed across platforms and excludes internal notes.
    sums = ''.join(f'{digest(p)}  {p.name}\n' for p in (archive, report_path, lock_path))
    (output / 'SHA256SUMS').write_text(sums, encoding='ascii', newline='\n')
    if notes:
        # Internal Actions data, bound by the acceptance artifact digest but not a public payload.
        (output / 'release-notes.md').write_bytes(notes)
    print(archive.name, lock['channel'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('assets', 'report', 'output'):
        cli.add_argument('--' + name, required=True, type=Path)
    package(**vars(cli.parse_args()))
