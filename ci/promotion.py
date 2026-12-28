"""Find the completed, same-repository acceptance for this exact merged tree. Never rebuild here."""
import json
import os
import re
import subprocess

from releases import LOCK, REPOS, ROOT, digest, order, require
from distribution import is_prerelease


def api(path):
    endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"
    return json.loads(subprocess.check_output(['gh', 'api', endpoint]))


def select(repo, commit, tree, lock_sha):
    branch = 'automation/releases-' + lock_sha[:16]
    prs = [p for p in api(f'commits/{commit}/pulls')
           if p['merged_at'] and p['merge_commit_sha'] == commit and p['base']['ref'] == 'main'
           and p['head']['ref'] == branch and p['head']['repo']['full_name'] == repo]
    require(len(prs) == 1, 'Expected one merged same-repository release proposal for this commit; '
            'check the accepted merge before requesting publication')
    pr, = prs
    head = pr['head']['sha']
    runs = api(f'actions/workflows/accept.yml/runs?head_sha={head}&per_page=100')['workflow_runs']
    candidates = [run for run in runs if run['head_sha'] == head and run['head_branch'] == branch
                  and run['head_repository']['full_name'] == repo
                  and run['event'] in ('pull_request', 'workflow_dispatch')]
    require(candidates, 'No candidate acceptance for the merged head; review the proposal and its verification')
    run = max(candidates, key=lambda r: (r['run_started_at'], r['id']))
    attempt = f"{run['id']} attempt {run['run_attempt']}"
    require(run['conclusion'] == 'success',
            f"Latest candidate acceptance {attempt} did not pass (conclusion: {run['conclusion']}). "
            'Check that run; do not use an earlier result.')
    expected = f"verified-pr-{pr['number']}-{tree}-{run['run_attempt']}"
    artifacts = api(f"actions/runs/{run['id']}/artifacts?per_page=100")['artifacts']
    named = [a for a in artifacts if a['name'] == expected]
    matches = [a for a in named if not a['expired']]
    require(not named or matches, f'Acceptance artifact for {attempt} has expired; arrange fresh candidate acceptance')
    require(len(matches) == 1, f'Missing or ambiguous artifact {expected} for {attempt}; check the accepted and merged trees')
    artifact, = matches
    require(re.fullmatch('sha256:[a-f0-9]{64}', artifact['digest']), 'Missing GitHub artifact digest')
    return run['id'], artifact


def main():
    require(LOCK['channel'] == 'release-candidate' and re.fullmatch('set-[a-f0-9]{16}', LOCK['suite']),
            'Not a published candidate lock')
    versions = [LOCK[key]['version'] for key in REPOS] + [LOCK['sso']['sdk']]
    for version in versions:
        order('v' + version)
    prerelease = is_prerelease(LOCK)
    tree = subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], text=True).strip()
    lock_sha = digest(ROOT / 'versions/candidate.toml')
    run, artifact = select(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_SHA'], tree, lock_sha)
    values = {'run': run, 'artifact': artifact['id'], 'digest': artifact['digest'], 'lock': lock_sha,
              'suite': LOCK['suite'], 'prerelease': str(prerelease).lower()}
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
        for key, value in values.items():
            print(f'{key}={value}', file=out)


if __name__ == '__main__':
    main()
