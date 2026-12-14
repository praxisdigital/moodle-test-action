import contextlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
import urllib.request

from parallel import Children
from web_server import CONTROLLER, start_server


@unittest.skipUnless(shutil.which("nginx") and shutil.which("php"), "requires nginx and PHP")
class WorkerWebServerTest(unittest.TestCase):
    def test_only_immutable_modules_are_reused_within_the_same_worker(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as resources:
            root = Path(temp)
            public = root / "public"
            (public / CONTROLLER).parent.mkdir(parents=True)
            (public / CONTROLLER).touch()
            (public / "r.php").write_text('''<?php
$file = basename($_SERVER['PATH_INFO']);
header('Content-Type: ' . ($file == 'html' ? 'text/html' : 'application/javascript'));
$policy = ['dev' => 'public, max-age=60', 'private' => 'private, max-age=60, immutable',
    'no-store' => 'public, no-store, max-age=60, immutable'];
header('Cache-Control: ' . ($policy[$file] ?? 'public, max-age=60, immutable'));
if ($file == 'cookie') { setcookie('fixture', '1'); }
if ($file == 'vary') { header('Vary: Accept-Language'); }
echo json_encode([getenv('BEHAT_CI_WORKER'), $_SERVER['HTTP_HOST'], $_SERVER['SERVER_PORT'],
    $_SERVER['PATH_INFO'], bin2hex(random_bytes(6))]);''')
            children = Children()
            try:
                for i in (0, 1):
                    start_server(children, i, root / f"report{i}", public, resources)
                client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

                def get(path, worker=0, **headers):
                    req = urllib.request.Request(f"http://127.0.0.1:{8000 + worker}/r.php/{path}", headers=headers)
                    with client.open(req, timeout=3) as response:
                        return json.load(response)

                asset = "core/esm/123/app"
                first = get(asset)
                self.assertEqual(first[:4], ["0", "127.0.0.1:8000", "8000", "/" + asset])
                self.assertEqual(first, get(asset))
                self.assertEqual(get(asset, worker=1)[0], "1")
                for path in ["core/esm/-1/app", "core/esm/123/dev", "core/esm/123/private", "core/esm/123/no-store",
                             "core/esm/123/html", "core/esm/123/cookie", "core/esm/123/app?variant=1", "api/example"]:
                    self.assertNotEqual(get(path), get(path), path)
                self.assertNotEqual(first, get(asset, **{"Cache-Control": "no-cache"}))
                self.assertNotEqual(first, get(asset, Authorization="Bearer fixture"))
                self.assertEqual(first, get(asset))
                variant = "core/esm/123/vary"
                en = get(variant, **{"Accept-Language": "en"})
                self.assertNotEqual(en, get(variant, **{"Accept-Language": "da"}))
                self.assertEqual(en, get(variant, **{"Accept-Language": "en"}))
            finally:
                children.close()

    def test_older_moodle_keeps_its_direct_web_server(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as resources:
            root = Path(temp)
            (root / "index.php").write_text("<?php echo getenv('BEHAT_CI_WORKER');")
            children = Children()
            try:
                start_server(children, 1, root / "report", root, resources)
                self.assertEqual(list(children.servers.values()), [(1, "PHP")])
                client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with client.open("http://127.0.0.1:8001/", timeout=3) as response:
                    self.assertEqual(response.read(), b"1")
            finally:
                children.close()
