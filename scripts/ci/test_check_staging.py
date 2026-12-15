"""check-staging.py must pass the real staging file and fail every regression."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT/'scripts/ci/check-staging.py'
GAMES = ROOT/'deploy/games.toml'


def render():
    env = {**os.environ, 'BULLETIN_OWNER_FINGERPRINT': 'SHA256:' + 'A' * 43}
    out = subprocess.run(
        ['docker', 'compose', '--env-file', '/dev/null', '-f', str(ROOT/'deploy/staging/docker-compose.yml'),
         'config', '--format', 'json'], env=env, check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


class CheckStagingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = render()

    def check(self, config):
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(config, f)
        self.addCleanup(os.unlink, f.name)
        return subprocess.run([sys.executable, str(CHECK), f.name, str(GAMES)], capture_output=True, text=True)

    def assert_rejected(self, mutate, message):
        config = copy.deepcopy(self.config)
        mutate(config)
        result = self.check(config)
        self.assertNotEqual(result.returncode, 0, f'accepted: {message}')
        self.assertIn(message, result.stderr)

    def test_real_staging_file_passes(self):
        result = self.check(self.config)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_rejects_caddy(self):
        self.assert_rejected(lambda c: c['services'].update(web={'image': 'caddy:2-alpine'}), 'services must be exactly')

    def test_rejects_replication(self):
        def mutate(c):
            c['services']['farm']['environment']['LITESTREAM_REPLICA_URL'] = 's3://bucket/farm/db'
        self.assert_rejected(mutate, "mentions 's3://'")

    def test_rejects_replication_guard_left_on(self):
        self.assert_rejected(lambda c: c['services']['chess']['environment'].update(CHESS_REQUIRE_REPLICATION='true'),
                             'CHESS_REQUIRE_REPLICATION')

    def test_rejects_stats_api(self):
        self.assert_rejected(lambda c: c['services']['router']['environment'].update(ARCADE_STATS_PATH='/x'),
                             'player-count API')

    def test_rejects_amd64(self):
        self.assert_rejected(lambda c: c['services']['moonminer'].update(platform='linux/amd64'), 'linux/arm64')

    def test_rejects_published_game_port(self):
        self.assert_rejected(lambda c: c['services']['bulletin'].update(
            ports=[{'target': 2222, 'published': '2226'}]), 'only through the router')

    def test_rejects_game_with_egress(self):
        self.assert_rejected(lambda c: c['networks']['ssharcade'].pop('internal'), 'must be internal')

    def test_rejects_memory_over_budget(self):
        self.assert_rejected(lambda c: c['services']['farm'].update(mem_limit=str(256 << 20)), 'budget')

    def test_rejects_gomemlimit_at_or_above_limit(self):
        self.assert_rejected(lambda c: c['services']['router']['environment'].update(GOMEMLIMIT='48MiB'), 'GOMEMLIMIT')

    def test_rejects_foreign_image(self):
        self.assert_rejected(lambda c: c['services']['farm'].update(image='docker.io/someone/farm:latest'), 'is not')


if __name__ == '__main__':
    unittest.main()
