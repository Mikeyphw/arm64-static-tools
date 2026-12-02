#!/usr/bin/env python3
"""GitHub Actions-only, explicitly approved stable publication of one candidate.

All GitHub writes occur through gh on the authenticated runner. Never rebuild a
candidate after physical acceptance, never retag or overwrite a draft. Network
and authorization failures are fatal; a failed draft is retained for review.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

import release_candidate as candidate
import release_metadata as metadata

ROOT = Path(__file__).resolve().parents[1]
REPO = candidate.REPO
ARTIFACT = 'ast-stable-release-candidate'
PACKAGE_WORKFLOW_ID = 420937101


def need(ok, why):
    if not ok:
        raise ValueError(why)


class GitHub:
    def __init__(self, root):
        self.root = root

    def command(self, *args):
        # Never log the workflow event input, GH_TOKEN, or untrusted argv.
        return subprocess.check_output(args, cwd=self.root, timeout=300)

    def api(self, suffix, *, paginate=False):
        args = ['gh', 'api', 'repos/' + REPO + suffix]
        if paginate:
            args += ['--paginate', '--slurp']
        raw = self.command(*args)
        return candidate.strict_json(raw)

    def releases(self):
        pages = self.api('/releases?per_page=100', paginate=True)
        need(isinstance(pages, list) and all(isinstance(p, list) for p in pages), 'Release inventory unavailable')
        return [r for page in pages for r in page]

    def branch_head(self):
        row = self.api('/git/ref/heads/master')
        need(row.get('ref') == 'refs/heads/master' and row['object']['type'] == 'commit', 'Unexpected master ref')
        return row['object']['sha']

    def tag_refs(self, tag):
        # No --exit-code: a successful empty response is proof of absence;
        # authentication/DNS failures throw instead of implying first release.
        raw = self.command('git', 'ls-remote', '--tags', 'origin', 'refs/tags/' + tag, 'refs/tags/' + tag + '^{}').decode()
        rows = {}
        for line in raw.splitlines():
            sha, ref = line.split('\t')
            need(candidate.GIT.fullmatch(sha) and ref in ('refs/tags/' + tag, 'refs/tags/' + tag + '^{}') and ref not in rows,
                 'Unexpected release tag inventory')
            rows[ref] = sha
        return rows

    def fetch_candidate(self, run_id, target):
        self.command('gh', 'run', 'download', str(run_id), '--repo', REPO, '--name', ARTIFACT, '--dir', str(target))

    def download_release(self, tag, target, pattern):
        self.command('gh', 'release', 'download', tag, '--repo', REPO, '--pattern', pattern, '--dir', str(target))

    def create_draft(self, tag, commit, folder, names):
        self.command('gh', 'release', 'create', tag, '--repo', REPO, '--target', commit, '--draft',
                     '--title', 'AST ' + tag, '--notes-file', str(folder / 'changelog.md'),
                     *(str(folder / name) for name in names))

    def publish_draft(self, tag):
        self.command('gh', 'release', 'edit', tag, '--repo', REPO, '--draft=false', '--latest')


def verify_hosted(api, commit, run_id):
    need(type(run_id) is int and run_id > 0, 'Exact candidate run ID required')
    workflow = api.api('/actions/workflows/release.yml')
    run = api.api('/actions/runs/' + str(run_id))
    need(run.get('id') == run_id and run.get('head_sha') == commit and run.get('head_branch') == 'master' and
         run.get('workflow_id') == workflow.get('id') and run.get('path') == '.github/workflows/release.yml' and
         run.get('event') == 'workflow_dispatch' and run.get('status') == 'completed' and run.get('conclusion') == 'success' and
         run.get('repository', {}).get('full_name') == REPO and run.get('head_repository', {}).get('full_name') == REPO,
         'Candidate run is not a successful exact-source release preparation')
    pages = api.api('/actions/runs/' + str(run_id) + '/artifacts?per_page=100', paginate=True)
    need(isinstance(pages, list) and all(isinstance(p.get('artifacts'), list) for p in pages), 'Artifact inventory unavailable')
    artifacts = [a for p in pages for a in p['artifacts'] if a.get('name') == ARTIFACT]
    need(len(artifacts) == 1 and artifacts[0].get('expired') is False and type(artifacts[0].get('id')) is int and
         0 < artifacts[0].get('size_in_bytes', 0) <= 100 * 1024 * 1024, 'Exact unexpired candidate artifact unavailable')
    # Independent post-merge package CI, not the release preparation itself.
    pages = api.api(f'/actions/workflows/{PACKAGE_WORKFLOW_ID}/runs?head_sha={commit}&event=push&branch=master&per_page=100', paginate=True)
    need(isinstance(pages, list) and all(isinstance(p.get('workflow_runs'), list) for p in pages), 'Package CI inventory unavailable')
    rows = [r for p in pages for r in p['workflow_runs'] if r.get('head_sha') == commit and r.get('head_branch') == 'master' and
            r.get('event') == 'push' and r.get('workflow_id') == PACKAGE_WORKFLOW_ID and r.get('repository', {}).get('full_name') == REPO]
    need(rows, 'No exact post-merge package CI run')
    latest = max(rows, key=lambda r: (r.get('run_number', 0), r.get('run_attempt', 0), r.get('id', 0)))
    need(latest.get('status') == 'completed' and latest.get('conclusion') == 'success', 'Latest exact-source package CI has not passed')
    return {'candidate_run_id': run_id, 'candidate_artifact_id': artifacts[0]['id'], 'package_run_id': latest['id']}


def previous_code(api, releases, root):
    stable = [r for r in releases if r.get('draft') is False and r.get('prerelease') is False]
    if not stable:
        # Only a successful complete inventory proves first release.
        return 0
    latest = api.api('/releases/latest')
    need(any(r.get('id') == latest.get('id') for r in stable) and latest.get('draft') is False and latest.get('prerelease') is False,
         'Latest stable release identity unavailable')
    tag = latest.get('tag_name', '')
    need(re.fullmatch(r'v[0-9]+(?:\.[0-9]+){1,3}', tag), 'Invalid previous stable tag')
    names = [a.get('name') for a in latest.get('assets', [])]
    need(names.count('update.json') == 1 and names.count('integrity.json') == 1, 'Previous stable feed/integrity asset missing or ambiguous')
    for name in ('update.json', 'integrity.json'):
        api.download_release(tag, root, name)
    feed = candidate.read_json(root / 'update.json')
    integrity = candidate.read_json(root / 'integrity.json')
    version = tag[1:]
    prefix = f'https://github.com/{REPO}/releases/download/{tag}/'
    code = feed.get('versionCode')
    need(type(code) is int and code > 0 and feed.get('version') == version and
         feed.get('zipUrl') == prefix + f'arm64-static-tools-{version}.zip' and feed.get('changelog') == prefix + 'changelog.md' and
         integrity.get('moduleId') == metadata.NAME and integrity.get('version') == version and integrity.get('versionCode') == code and
         isinstance(integrity.get('zipSha256'), str) and candidate.HEX.fullmatch(integrity['zipSha256']),
         'Previous stable feed/integrity invalid')
    return code


def release_roster(releases):
    """Stable publication identity excludes download counts and other live statistics."""
    fields = ('id', 'tag_name', 'draft', 'prerelease', 'target_commitish', 'published_at')
    assets = ('id', 'name', 'size', 'digest', 'updated_at')
    rows = [{**{key: row.get(key) for key in fields},
             'assets': sorted(({key: a.get(key) for key in assets} for a in row.get('assets', [])),
                              key=lambda a: str(a['name']))} for row in releases]
    return candidate.digest(candidate.canonical(sorted(rows, key=lambda row: str(row['id']))))

def check_new_release(api, commit, tag):
    need(api.branch_head() == commit, 'Master changed: prepare and qualify the new source')
    releases = api.releases()
    need(not any(r.get('tag_name') == tag for r in releases), 'Release or draft already exists; review it without replay')
    need(not api.tag_refs(tag), 'Release tag already exists; never retag')
    return releases


def validate_draft(api, commit, tag, folder, names):
    rows = [r for r in api.releases() if r.get('tag_name') == tag]
    need(len(rows) == 1, 'Draft identity unavailable; preserve it for review')
    draft = rows[0]
    need(draft.get('draft') is True and draft.get('prerelease') is False and draft.get('target_commitish') == commit and
         sorted(a.get('name') for a in draft.get('assets', [])) == sorted(names), 'Draft target or asset roster differs')
    with tempfile.TemporaryDirectory(prefix='ast-draft-readback-') as tmp:
        dst = Path(tmp)
        api.download_release(tag, dst, '*')
        need({p.name for p in dst.iterdir()} == set(names), 'Draft readback roster differs')
        for name in names:
            p = dst / name
            need(p.is_file() and not p.is_symlink() and metadata.digest(p) == metadata.digest(folder / name),
                 'Draft asset readback digest differs: ' + name)
    return draft


def publish(root, api, *, commit, tree, run_id, acceptance, approve):
    need(approve == 'PUBLISH VERIFIED CANDIDATE', 'Explicit publication confirmation required')
    candidate.bind_source(root, commit, tree)
    need(api.branch_head() == commit, 'Master no longer matches the reviewed source')
    hosted = verify_hosted(api, commit, run_id)
    with tempfile.TemporaryDirectory(prefix='ast-release-publish-') as tmp:
        stage = Path(tmp)
        folder = stage / 'candidate'
        folder.mkdir()
        api.fetch_candidate(run_id, folder)
        identity = candidate.verify(root, folder, repository=REPO, commit=commit, tree=tree, run_id=run_id)
        physical = candidate.validate_acceptance(identity, acceptance)
        tag = 'v' + identity['version']
        releases = check_new_release(api, commit, tag)
        release_snapshot = release_roster(releases)
        old = stage / 'previous'; old.mkdir()
        need(identity['version_code'] > previous_code(api, releases, old), 'Release versionCode must strictly increase')
        # Publish only a compact, sanitized scope statement. The raw boot hashes,
        # device reports and any raw logs remain outside the stable asset set.
        qualification = {'schema': 'ast.release-qualification.v1', 'source_commit': commit, 'source_tree': tree,
                         'zip_sha256': identity['zip_sha256'], 'hosted': hosted, 'device': physical,
                         'device_evidence_kind': 'operator-attested; not independently authenticated hardware proof'}
        candidate.write_new(folder / 'qualification.json', candidate.canonical(qualification))
        names = candidate.asset_names(identity) + ['candidate.json', 'qualification.json']
        need(release_roster(check_new_release(api, commit, tag)) == release_snapshot,
             'Release inventory changed before draft creation')
        api.create_draft(tag, commit, folder, names)
        draft = validate_draft(api, commit, tag, folder, names)
        need(api.branch_head() == commit, 'Master changed before publication; draft retained')
        need(release_roster([r for r in api.releases() if r.get('id') != draft['id']]) == release_snapshot,
             'Release inventory changed before publication; draft retained')
        # GitHub may have created the tag during draft creation. If present,
        # verify its exact target; never change or remove it.
        refs = api.tag_refs(tag)
        if refs:
            need(refs.get('refs/tags/' + tag + '^{}', refs.get('refs/tags/' + tag)) == commit, 'Draft tag target differs; draft retained')
        api.publish_draft(tag)
        # No replay if this readback fails after publication.
        latest = api.api('/releases/latest')
        need(latest.get('id') == draft.get('id') and latest.get('tag_name') == tag and latest.get('draft') is False and
             latest.get('prerelease') is False and latest.get('target_commitish') == commit and
             sorted(a.get('name') for a in latest.get('assets', [])) == sorted(names), 'Stable release readback refused; inspect published state before retry')
        refs = api.tag_refs(tag)
        need(refs and refs.get('refs/tags/' + tag + '^{}', refs.get('refs/tags/' + tag)) == commit,
             'Published tag does not resolve to expected source; inspect without replay')
        return {'published': True, 'tag': tag, 'release_id': latest['id'], 'source_commit': commit,
                'source_tree': tree, 'zip_sha256': identity['zip_sha256'], **hosted,
                'device_acceptance': physical, 'release_url': latest.get('html_url')}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--commit', required=True); p.add_argument('--tree', required=True)
    p.add_argument('--candidate-run-id', type=int, required=True)
    p.add_argument('--event', required=True, type=Path)
    a = p.parse_args(argv)
    # Read the runner's dispatch event from its file rather than interpolating
    # untrusted input into shell or exposing it on a subprocess command line.
    event = candidate.read_json(a.event, limit=1024 * 1024)
    inputs = event['inputs']
    need(event.get('repository', {}).get('full_name') == REPO and inputs.get('operation') == 'publish' and
         inputs.get('candidate_run_id') == str(a.candidate_run_id), 'Wrong dispatch event or candidate run')
    raw = inputs.get('device_acceptance', '')
    need(isinstance(raw, str) and 0 < len(raw.encode()) <= 65536, 'Device acceptance JSON missing or oversized')
    result = publish(ROOT, GitHub(ROOT), commit=a.commit, tree=a.tree, run_id=a.candidate_run_id,
                     acceptance=candidate.strict_json(raw), approve=inputs.get('confirmation'))
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        # Do not include arbitrary gh output or input. Retain any draft; never
        # automatically delete, update or recreate an uncertain release.
        print('AST_STABLE_RELEASE_REFUSED: ' + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
        raise SystemExit(2) from exc
