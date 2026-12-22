from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import patch

try:
    from psycopg.conninfo import conninfo_to_dict
except ImportError:  # Optional [postgres] extra; stdlib-only runs skip DSN tests.
    conninfo_to_dict = None

from jarvis_os.config import CONTAINER_CA, Settings, read_runtime_file, secure_dsn

KEY = "a" * 64  # Synthetic fixture.
DSN = f"host=fixture.invalid user=jarvis_runtime.test sslmode=verify-full sslrootcert={CONTAINER_CA}"


class ConfigurationTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.runtime_file = self.directory / "runtime.env"
        self.ca = self.directory / "supabase-ca.crt"
        self.ca.write_text("certificate fixture")
        self.ca.chmod(0o644)
        self.enterContext(patch.dict("os.environ", clear=True))

    def write(self, text, mode=0o600):
        self.runtime_file.write_text(text)
        self.runtime_file.chmod(mode)

    @skipIf(conninfo_to_dict is None, "optional psycopg[binary] extra not installed")
    def test_canonical_host_mapping_preserves_file_and_values(self):
        body = f"# Fixture\nJARVIS_DATABASE_URL={DSN}\nJARVIS_DASHBOARD_KEY={KEY}\nTELEGRAM_USER_ID=42\n"
        self.write(body)
        settings = Settings.from_file(self.runtime_file)
        options = conninfo_to_dict(settings.database_dsn())
        self.assertEqual(options["sslrootcert"], str(self.ca))
        self.assertEqual(options["sslmode"], "verify-full")
        self.assertEqual(options["gssencmode"], "disable")
        self.assertEqual(settings.require_dashboard_key(), KEY)
        self.assertEqual(settings.require_recipient(), 42)
        self.assertEqual(self.runtime_file.read_text(), body)
        self.assertNotIn(KEY, repr(settings))

    def test_private_file_is_required_and_symlinks_are_refused(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            read_runtime_file(self.runtime_file)
        self.write(f"JARVIS_DASHBOARD_KEY={KEY}", 0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            read_runtime_file(self.runtime_file)
        link = self.directory / "link"
        link.symlink_to(self.runtime_file)
        with self.assertRaisesRegex(ValueError, "symlink"):
            read_runtime_file(link)

    def test_format_errors_report_line_without_redacted_values(self):
        for text in ("export TELEGRAM_BOT_TOKEN=private-fixture", "TELEGRAM_BOT_TOKEN='private-fixture'",
                     "UNKNOWN=private-fixture", "TELEGRAM_BOT_TOKEN=some\nTELEGRAM_BOT_TOKEN=private-fixture",
                     "TELEGRAM_BOT_TOKEN=private-fixture\x00"):
            with self.subTest(form=text.split("=")[0]):
                self.write(text)
                with self.assertRaisesRegex(ValueError, "line") as context:
                    read_runtime_file(self.runtime_file)
                self.assertNotIn("private-fixture", str(context.exception))

    def test_recipient_alias_conflicts_are_rejected(self):
        with patch.dict("os.environ", {"TELEGRAM_USER_ID": "42", "TELEGRAM_ALLOWED_USER_ID": "43"}):
            with self.assertRaisesRegex(ValueError, "disagree"):
                Settings.from_environment()

    def test_missing_dashboard_key(self):
        with self.assertRaisesRegex(ValueError, "JARVIS_DASHBOARD_KEY"):
            Settings.from_environment().require_dashboard_key()

    @skipIf(conninfo_to_dict is None, "optional psycopg[binary] extra not installed")
    def test_bad_tls_role_ca_and_conninfo_fail_closed(self):
        good = DSN.replace(str(CONTAINER_CA), str(self.ca))
        self.assertIn("gssencmode=disable", secure_dsn(good))
        for bad in (good.replace("jarvis_runtime.test", "postgres"), good.replace("verify-full", "require"),
                    good.replace("fixture.invalid", "/tmp"), good + " service=fixture",
                    good.replace(str(self.ca), "relative.crt"), DSN.replace(str(CONTAINER_CA), "/missing.crt"),
                    "synthetic-secret"):
            with self.assertRaises(ValueError) as context:
                secure_dsn(bad)
            self.assertNotIn("synthetic-secret", str(context.exception))
        with patch.dict("os.environ", {"PGSERVICE": "fixture"}):
            with self.assertRaisesRegex(ValueError, "service"):
                secure_dsn(good)

    @skipIf(conninfo_to_dict is None, "optional psycopg[binary] extra not installed")
    def test_unexpected_conninfo_parameter_types_fail_closed(self):
        options = conninfo_to_dict(DSN)
        for key, message in (
            ("user", "explicit database host"),
            ("host", "explicit database host"),
            ("sslrootcert", "absolute sslrootcert"),
        ):
            for value in (None, 42):
                with self.subTest(key=key, value=value):
                    with patch("psycopg.conninfo.conninfo_to_dict",
                               return_value={**options, key: value}):
                        with self.assertRaisesRegex(ValueError, message):
                            secure_dsn(DSN, ca_override=self.ca)

    @skipIf(conninfo_to_dict is None, "optional psycopg[binary] extra not installed")
    def test_empty_ca_file_fails(self):
        self.ca.write_text("")
        with self.assertRaisesRegex(ValueError, "nonempty"):
            secure_dsn(DSN, ca_override=self.ca)
