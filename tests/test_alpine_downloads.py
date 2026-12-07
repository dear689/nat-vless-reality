import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import test_installers as installers
from test_downloads import last_option, shell_path


SHELL = os.environ.get("INSTALLER_TEST_SHELL") or shutil.which("sh")
XRAY_METADATA = "https://api.github.com/repos/XTLS/Xray-core/releases/latest"
CLOUDFLARED_METADATA = "https://api.github.com/repos/cloudflare/cloudflared/releases/latest"
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/download/"
    "2099.1.0/cloudflared-linux-amd64"
)
XRAY_TAG = "v99.1-test"


@unittest.skipUnless(SHELL, "A POSIX shell is required")
class AlpineDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.stage = self.root / "stage with spaces"
        self.stage.mkdir()
        self.fixtures = self.root / "release fixtures"
        self.fixtures.mkdir()
        self.bin = self.root / "mock tools"
        self.bin.mkdir()
        self.calls = self.root / "curl-calls"
        self.unzip_log = self.root / "unzip-calls"
        self.chmod_log = self.root / "chmod-calls"
        self.apk_log = self.root / "apk-calls"
        self.sentinel = self.root / "existing-file"
        self.sentinel.write_text("keep-existing-data", encoding="utf-8")
        self.archive = b"synthetic-xray-archive"
        self.cloudflared = b"synthetic-cloudflared-binary"
        (self.fixtures / "xray.zip").write_bytes(self.archive)
        self.put("xray-release.json", json.dumps({"tag_name": XRAY_TAG}))
        self.put("next-xray-release.json", json.dumps({"tag_name": "v100.2"}))
        self.put(
            "xray.zip.dgst",
            "SHA2-256= " + hashlib.sha256(self.archive).hexdigest() + "\n",
        )
        (self.fixtures / "cloudflared").write_bytes(self.cloudflared)
        self.put("cloudflared-release.json", json.dumps({
            "assets": [
                {
                    "name": "cloudflared-linux-arm64",
                    "browser_download_url": CLOUDFLARED_URL + "-wrong-architecture",
                    "digest": "sha256:" + "0" * 64,
                },
                {
                    "name": "cloudflared-linux-amd64",
                    "browser_download_url": CLOUDFLARED_URL,
                    "digest": "sha256:" + hashlib.sha256(self.cloudflared).hexdigest(),
                },
            ],
        }))
        curl = self.bin / "curl"
        curl.write_text(
            r'''#!/bin/sh
set -eu
printf '%s\0' "$@" >> "$TEST_CURL_LOG"
printf '\0' >> "$TEST_CURL_LOG"
output=
url=
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o|--output) output=$2; shift ;;
    https://*|http://*) url=$1 ;;
  esac
  shift
done
if [ "$url" = "$TEST_CURL_FAIL_URL" ]; then
  printf 'partial-download' > "$output"
  exit "$TEST_CURL_EXIT"
fi
case "$url" in
  https://api.github.com/repos/XTLS/Xray-core/releases/latest)
    fixture=xray-release.json ;;
  https://github.com/XTLS/Xray-core/releases/download/*/Xray-linux-*.zip.dgst)
    fixture=xray.zip.dgst ;;
  https://github.com/XTLS/Xray-core/releases/download/*/Xray-linux-*.zip)
    fixture=xray.zip ;;
  https://api.github.com/repos/cloudflare/cloudflared/releases/latest)
    fixture=cloudflared-release.json ;;
  https://github.com/cloudflare/cloudflared/releases/download/*/cloudflared-linux-amd64)
    fixture=cloudflared ;;
  *)
    printf 'Unexpected test URL: %s\n' "$url" >&2
    exit 99 ;;
esac
cp "$TEST_FIXTURES/$fixture" "$output"
if [ "$fixture" = xray-release.json ] && [ "$TEST_ADVANCE_RELEASE" = 1 ]; then
  cp "$TEST_FIXTURES/next-xray-release.json" "$TEST_FIXTURES/xray-release.json"
fi
''',
            encoding="utf-8",
            newline="\n",
        )
        curl.chmod(0o755)

    def put(self, name, body):
        (self.fixtures / name).write_text(body, encoding="utf-8", newline="\n")

    def functions(self, *names):
        return "\n".join(
            installers.shell_function(installers.ALPINE, name)
            for name in ("fail", "download_file", *names)
        ) + "\n"

    def xray_steps(self):
        if not installers.JQ:
            self.skipTest("jq is required for release metadata tests")
        start = installers.ALPINE.index(
            'case "$(uname -m)" in\n  x86_64 | amd64) machine=64'
        )
        end = installers.ALPINE.index('\nuuid=$("$tmp_dir/xray" uuid)', start)
        return installers.ALPINE[start:end] + "\n"

    def cloudflared_steps(self):
        if not installers.JQ:
            self.skipTest("jq is required for release metadata tests")
        start = installers.ALPINE.index('    asset_name="cloudflared-linux-')
        last = '    chmod 755 "$tmp_dir/cloudflared"'
        end = installers.ALPINE.index(last, start) + len(last)
        return installers.ALPINE[start:end] + "\n"

    def cleanup_setup(self):
        start = installers.ALPINE.index("xray_commit_started=0")
        end = installers.ALPINE.index("\n# Install dependencies", start)
        return (
            installers.shell_function(installers.ALPINE, "cleanup_install") + "\n"
            + installers.ALPINE[start:end] + "\nbuild_deps_started=1\n"
        )

    def run_shell(self, code, *, fail_url="", status=28, advance=False, machine="x86_64"):
        environment = os.environ.copy()
        environment.pop("MSYS_NO_PATHCONV", None)
        environment.update(
            TEST_CURL_BIN=shell_path(self.bin),
            TEST_CURL_LOG=shell_path(self.calls),
            TEST_CURL_FAIL_URL=fail_url,
            TEST_CURL_EXIT=str(status),
            TEST_ADVANCE_RELEASE="1" if advance else "0",
            TEST_FIXTURES=shell_path(self.fixtures),
            TEST_UNZIP_LOG=shell_path(self.unzip_log),
            TEST_CHMOD_LOG=shell_path(self.chmod_log),
            TEST_APK_LOG=shell_path(self.apk_log),
            TEST_MACHINE=machine,
            TEST_JQ=shell_path(installers.JQ) if installers.JQ else "",
            tmp_dir=shell_path(self.stage),
            cloudflare_arch="amd64",
        )
        jq_options = "-b " if os.name == "nt" else ""
        # Native Windows jq needs binary output to avoid adding CR to shell values.
        mocks = (
            'jq() { "$TEST_JQ" ' + jq_options + '"$@"; }\n'
            + r'''
uname() { printf '%s\n' "$TEST_MACHINE"; }
unzip() {
  printf '%s\n' "$*" >> "$TEST_UNZIP_LOG"
  printf 'synthetic-xray-binary'
}
chmod() {
  printf '%s\n' "$*" >> "$TEST_CHMOD_LOG"
  command chmod "$@"
}
apk() {
  printf '%s\n' "$*" >> "$TEST_APK_LOG"
  case "$1" in info|del) return 0 ;; *) return 99 ;; esac
}
'''
        )
        return subprocess.run(
            [SHELL, "-s"],
            input='set -eu\nPATH="$TEST_CURL_BIN:$PATH"\nexport PATH\n' + mocks + code,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            cwd=self.root,
        )

    def curl_calls(self):
        if not self.calls.exists():
            return []
        return [
            [argument.decode("utf-8") for argument in call.split(b"\0")]
            for call in self.calls.read_bytes().removesuffix(b"\0\0").split(b"\0\0")
        ]

    def urls(self):
        return [
            next(argument for argument in arguments if argument.startswith("https://"))
            for arguments in self.curl_calls()
        ]

    def assert_bounded_download(self, arguments):
        self.assertEqual(arguments[0], "--disable")
        for option in ("--fail", "--show-error", "--location", "--progress-bar"):
            self.assertIn(option, arguments)
        for option, value in (
            ("--proto", "=https"),
            ("--proto-redir", "=https"),
            ("--connect-timeout", "10"),
            ("--max-time", "180"),
            ("--speed-time", "30"),
            ("--speed-limit", "512"),
            ("--retry", "2"),
            ("--retry-delay", "2"),
            ("--retry-max-time", "190"),
        ):
            self.assertEqual(last_option(arguments, option), value)
        self.assertNotIn("-k", arguments)
        self.assertNotIn("--insecure", arguments)

    def test_successful_download_has_visible_stage_and_bounded_https_options(self):
        result = self.run_shell(
            self.functions()
            + 'download_file "' + XRAY_METADATA + '" '
              '"$tmp_dir/download with spaces" "synthetic release metadata"\n'
              'printf "download-finished\\n"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Downloading synthetic release metadata", result.stdout)
        self.assertIn("download-finished", result.stdout)
        self.assertEqual(
            json.loads((self.stage / "download with spaces").read_text(encoding="utf-8")),
            {"tag_name": XRAY_TAG},
        )
        calls = self.curl_calls()
        self.assertEqual(len(calls), 1)
        self.assert_bounded_download(calls[0])
        self.assertEqual(
            last_option(calls[0], "--output"), shell_path(self.stage / "download with spaces")
        )

    def test_failed_download_removes_partial_and_reports_curl_status(self):
        for status in (22, 28, 60):
            with self.subTest(curl_status=status):
                self.calls.unlink(missing_ok=True)
                result = self.run_shell(
                    self.functions()
                    + 'download_file "' + XRAY_METADATA + '" '
                      '"$tmp_dir/download with spaces" "synthetic release metadata"\n'
                      'printf "unexpected-success\\n"\n',
                    fail_url=XRAY_METADATA,
                    status=status,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("synthetic release metadata download failed", result.stderr)
                self.assertIn(f"curl status {status}", result.stderr)
                self.assertNotIn("unexpected-success", result.stdout)
                self.assertFalse((self.stage / "download with spaces").exists())
                self.assertEqual(self.sentinel.read_text(), "keep-existing-data")
                self.assertEqual(len(self.curl_calls()), 1)

    def test_xray_archive_and_digest_stay_pinned_when_latest_changes(self):
        for machine, asset in (
            ("x86_64", "64"), ("aarch64", "arm64-v8a"), ("armv7l", "arm32-v7a")
        ):
            with self.subTest(machine=machine):
                self.calls.unlink(missing_ok=True)
                self.put("xray-release.json", json.dumps({"tag_name": XRAY_TAG}))
                result = self.run_shell(
                    self.functions() + self.xray_steps(),
                    advance=True,
                    machine=machine,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                archive_url = (
                    "https://github.com/XTLS/Xray-core/releases/download/"
                    + XRAY_TAG + "/Xray-linux-" + asset + ".zip"
                )
                self.assertEqual(
                    self.urls(), [XRAY_METADATA, archive_url, archive_url + ".dgst"]
                )
                self.assertEqual(
                    json.loads((self.fixtures / "xray-release.json").read_text()),
                    {"tag_name": "v100.2"},
                )
                self.assertEqual((self.stage / "xray").read_bytes(), b"synthetic-xray-binary")
                for arguments in self.curl_calls():
                    self.assert_bounded_download(arguments)
                for stage in ("Xray release metadata", "Xray archive", "Xray SHA256 digest"):
                    self.assertIn("Downloading " + stage, result.stdout)

    def test_invalid_xray_release_metadata_stops_before_archive_download(self):
        bodies = ["not JSON", "{}", "[]"]
        bodies.extend(json.dumps({"tag_name": value}) for value in (
            None, False, 17, [], "", "/bad", "../bad", "-v1", ".", "..",
            "v1/bad", "v1?download=1", "v1 bad", "v1\nbad", "v1$(bad)",
        ))
        for body in bodies:
            with self.subTest(metadata=body):
                self.calls.unlink(missing_ok=True)
                self.put("xray-release.json", body)
                result = self.run_shell(self.functions() + self.xray_steps())
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Could not determine a valid Xray release version", result.stderr)
                self.assertEqual(self.urls(), [XRAY_METADATA])
                self.assertFalse((self.stage / "xray.zip").exists())
                self.assertFalse(self.unzip_log.exists())

    def test_xray_checksum_failure_stops_before_extraction(self):
        for digest in ("SHA2-256= " + "0" * 64 + "\n", "SHA2-512= wrong\n"):
            with self.subTest(digest=digest):
                self.calls.unlink(missing_ok=True)
                self.put("xray.zip.dgst", digest)
                result = self.run_shell(self.functions() + self.xray_steps())
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Xray archive SHA256 mismatch", result.stderr)
                self.assertEqual(len(self.curl_calls()), 3)
                self.assertFalse(self.unzip_log.exists())
                self.assertFalse((self.stage / "xray").exists())

    def test_each_xray_download_failure_cleans_staging_and_temporary_packages(self):
        archive_url = (
            "https://github.com/XTLS/Xray-core/releases/download/"
            + XRAY_TAG + "/Xray-linux-64.zip"
        )
        for index, (url, label, filename) in enumerate((
            (XRAY_METADATA, "Xray release metadata", "xray-release.json"),
            (archive_url, "Xray archive", "xray.zip"),
            (archive_url + ".dgst", "Xray SHA256 digest", "xray.zip.dgst"),
        )):
            with self.subTest(stage=label):
                self.stage.mkdir(exist_ok=True)
                self.calls.unlink(missing_ok=True)
                result = self.run_shell(
                    self.functions() + self.cleanup_setup() + self.xray_steps(),
                    fail_url=url,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(label + " download failed (curl status 28)", result.stderr)
                self.assertEqual(len(self.curl_calls()), index + 1)
                self.assertFalse((self.stage / filename).exists())
                self.assertFalse(self.stage.exists())
                self.assertFalse(self.unzip_log.exists())
                self.assertEqual(self.sentinel.read_text(), "keep-existing-data")
        self.assertEqual(
            self.apk_log.read_text().splitlines(),
            ["info -e .nat-vless-build-deps", "del .nat-vless-build-deps"] * 3,
        )

    def test_cloudflared_selects_asset_and_checksum_from_one_manifest(self):
        result = self.run_shell(self.functions() + self.cloudflared_steps())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.urls(), [CLOUDFLARED_METADATA, CLOUDFLARED_URL])
        self.assertEqual((self.stage / "cloudflared").read_bytes(), self.cloudflared)
        self.assertTrue(self.chmod_log.exists())
        for arguments in self.curl_calls():
            self.assert_bounded_download(arguments)
        for stage in ("Cloudflare Tunnel release metadata", "Cloudflare Tunnel binary"):
            self.assertIn("Downloading " + stage, result.stdout)

    def test_cloudflared_missing_asset_or_digest_stops_before_binary_download(self):
        bodies = (
            "not JSON", "{}",
            json.dumps({"assets": []}),
            json.dumps({"assets": [{
                "name": "cloudflared-linux-amd64", "browser_download_url": CLOUDFLARED_URL,
            }]}),
        )
        for body in bodies:
            with self.subTest(metadata=body):
                self.calls.unlink(missing_ok=True)
                self.put("cloudflared-release.json", body)
                result = self.run_shell(self.functions() + self.cloudflared_steps())
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Cloudflare Tunnel", result.stderr)
                self.assertEqual(self.urls(), [CLOUDFLARED_METADATA])
                self.assertFalse((self.stage / "cloudflared").exists())
                self.assertFalse(self.chmod_log.exists())

    def test_cloudflared_checksum_failure_stops_before_chmod(self):
        self.put("cloudflared", "corrupt-binary")
        result = self.run_shell(self.functions() + self.cloudflared_steps())
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Cloudflare Tunnel binary SHA256 mismatch", result.stderr)
        self.assertEqual(self.urls(), [CLOUDFLARED_METADATA, CLOUDFLARED_URL])
        self.assertFalse(self.chmod_log.exists())

    def test_each_cloudflared_download_failure_removes_partial_output(self):
        for index, (url, label, filename) in enumerate((
            (CLOUDFLARED_METADATA, "Cloudflare Tunnel release metadata", "cloudflared-release.json"),
            (CLOUDFLARED_URL, "Cloudflare Tunnel binary", "cloudflared"),
        )):
            with self.subTest(stage=label):
                self.calls.unlink(missing_ok=True)
                result = self.run_shell(
                    self.functions() + self.cloudflared_steps(),
                    fail_url=url,
                    status=22,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(label + " download failed (curl status 22)", result.stderr)
                self.assertEqual(len(self.curl_calls()), index + 1)
                self.assertFalse((self.stage / filename).exists())
                self.assertFalse(self.chmod_log.exists())
                self.assertEqual(self.sentinel.read_text(), "keep-existing-data")


if __name__ == "__main__":
    unittest.main()
