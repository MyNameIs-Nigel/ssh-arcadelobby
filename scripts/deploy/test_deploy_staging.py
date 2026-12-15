"""Exercise remote-deploy-staging.sh with a stateful Docker substitute.

Keep identical in every fleet repo, like the script it tests.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name('remote-deploy-staging.sh').resolve()
DIGEST = 'sha256:' + 'a' * 64
VERSION = 'staging.0123abc'
DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
p=Path(os.environ['MOCK_STATE']); state=json.loads(p.read_text()); args=sys.argv[1:]
state['calls'].append(args); p.write_text(json.dumps(state))
key=os.environ['SERVICE'].upper()+'_IMAGE'
def image():
    if key in os.environ: return os.environ[key]  # Compose: shell beats .env
    text=Path('.env').read_text() if Path('.env').exists() else ''
    return dict(l.split('=',1) for l in text.splitlines() if '=' in l).get(key,'unpinned:staging')
if args[:3]==['compose','config','--images']: print(image())
elif args[:2]==['compose','up']:
    state['running']=image(); p.write_text(json.dumps(state))
elif args[:3]==['compose','exec','-T']:
    if state.get('running')==os.environ['IMAGE'] and not state.get('bad'):
        print('SSH-2.0-'+os.environ['VERSION'])
    else: print('SSH-2.0-old')
elif args[0]=='pull': sys.exit(1 if state.get('pull_fail') else 0)
elif args[:2]==['image','prune']: pass
else: raise SystemExit('unexpected docker call: '+str(args))
'''


class StagingDeployTest(unittest.TestCase):
    def deploy(self, service='farm', marker=True, environ=None, **flags):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = self.path = Path(temp.name)
        binpath = path/'bin'; binpath.mkdir()
        (binpath/'docker').write_text(DOCKER)
        (binpath/'flock').write_text('#!/bin/sh\nexit 0\n')
        (binpath/'sleep').write_text('#!/bin/sh\nexit 0\n')
        for tool in binpath.iterdir(): tool.chmod(0o755)
        (path/'state.json').write_text(json.dumps({'calls': [], **flags}))
        (path/'.env').write_text('BULLETIN_OWNER_FINGERPRINT=SHA256:keep\nCHESS_IMAGE=pinned-chess\n')
        for name in ['docker-compose.yml', 'games.toml']: (path/name).write_text('old '+name)
        if marker: (path/'.ssharcade-staging').write_text('')
        self.inode = (path/'games.toml').stat().st_ino
        repo = 'ssh-arcadelobby' if service == 'router' else 'ssh-'+service
        self.image = f'ghcr.io/mynameis-nigel/{repo}@{DIGEST}'
        env = {**os.environ, 'PATH': str(binpath)+os.pathsep+os.environ['PATH'],
               'MOCK_STATE': str(path/'state.json'), 'COMPOSE_DIR': str(path),
               'SERVICE': service, 'IMAGE': self.image, 'VERSION': VERSION, 'PROBE_ATTEMPTS': '2',
               'COMPOSE_B64': base64.b64encode(b'new compose').decode(),
               'GAMES_B64': base64.b64encode(b'new games').decode(),
               **(environ or {})}
        self.result = subprocess.run(['sh', str(SCRIPT)], env=env, text=True, capture_output=True)
        self.state = json.loads((path/'state.json').read_text())
        return self.result

    def calls(self, *prefix):
        return [c for c in self.state['calls'] if c[:len(prefix)] == list(prefix)]

    def test_game_deploy_pins_digest_restarts_only_that_game_and_prunes(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        env = (self.path/'.env').read_text()
        self.assertIn('FARM_IMAGE='+self.image, env)
        self.assertIn('CHESS_IMAGE=pinned-chess', env)
        self.assertIn('BULLETIN_OWNER_FINGERPRINT=SHA256:keep', env)
        self.assertEqual(self.calls('compose', 'up'), [['compose', 'up', '-d', '--no-deps', '--pull', 'never', 'farm']])
        self.assertEqual(self.calls('pull'), [['pull', '--quiet', '--platform', 'linux/arm64', self.image]])
        self.assertTrue(self.calls('image', 'prune'))
        self.assertEqual((self.path/'docker-compose.yml').read_text(), 'old docker-compose.yml')

    def test_router_deploy_writes_fleet_config_in_place_and_converges(self):
        result = self.deploy(service='router')
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual((self.path/'docker-compose.yml').read_text(), 'new compose')
        self.assertEqual((self.path/'games.toml').read_text(), 'new games')
        self.assertEqual((self.path/'games.toml').stat().st_ino, self.inode)
        self.assertEqual(self.calls('compose', 'up'), [['compose', 'up', '-d', '--pull', 'missing', '--remove-orphans']])

    def test_wrong_banner_fails_without_rollback(self):
        self.assertNotEqual(self.deploy(bad=True).returncode, 0)
        self.assertIn('FARM_IMAGE='+self.image, (self.path/'.env').read_text())
        self.assertEqual(len(self.calls('compose', 'up')), 1)
        self.assertFalse(self.calls('image', 'prune'))
        self.assertIn('No rollback', self.result.stderr)

    def test_inherited_image_variable_cannot_override_pin(self):
        result = self.deploy(environ={'FARM_IMAGE': 'ghcr.io/evil/farm:latest'})
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.state['running'], self.image)

    def test_refuses_host_not_marked_staging(self):
        self.assertNotEqual(self.deploy(marker=False).returncode, 0)
        self.assertIn('not marked as staging', self.result.stderr)
        self.assertEqual(self.state['calls'], [])

    def test_rejects_tags_and_release_versions(self):
        self.assertNotEqual(self.deploy(environ={'IMAGE': 'ghcr.io/mynameis-nigel/ssh-farm:staging'}).returncode, 0)
        self.assertEqual(self.state['calls'], [])
        self.assertNotEqual(self.deploy(environ={'VERSION': '2.4.3'}).returncode, 0)
        self.assertEqual(self.state['calls'], [])

    def test_failed_pull_changes_nothing(self):
        self.assertNotEqual(self.deploy(pull_fail=True).returncode, 0)
        self.assertNotIn('FARM_IMAGE', (self.path/'.env').read_text())
        self.assertFalse(self.calls('compose', 'up'))


if __name__ == '__main__':
    unittest.main()
