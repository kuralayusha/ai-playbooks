"""Fixes from the first outside-style install: a typed secret is never echoed, a refused mail password reads as one,
and notes can have a default folder."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "core", "lib"))

from mocks import MockSMTP  # noqa: E402
from test_core import Sandbox  # noqa: E402
from aipb import channels  # noqa: E402


class SecretTests(unittest.TestCase):
    def test_a_typed_secret_is_not_echoed(self):
        s = Sandbox()
        try:
            s.aipb("init", "--scope", "user")
            r = s.aipb("secret", "set", "channel-email", "abcd", "efgh", "ijkl", check=False)
            self.assertEqual(r.returncode, 2)
            self.assertIn("do not type the secret", r.stderr)
            self.assertNotIn("efgh", r.stdout + r.stderr)
        finally:
            s.cleanup()


class NotesDefaultTests(unittest.TestCase):
    def test_default_folder(self):
        s = Sandbox()
        try:
            s.aipb("init", "--scope", "user")
            s.aipb("notes", "collections", "default", "notlar")
            self.assertIn("notlar/", s.aipb("notes", "add", "first").stdout)
            self.assertIn("ideas", s.aipb("notes", "collections", "add", "ideas").stdout)
            self.assertIn("ideas/", s.aipb("notes", "add", "second", "--collection", "ideas").stdout)
            s.aipb("notes", "collections", "rm", "notlar", "--yes")
            self.assertIn("inbox/", s.aipb("notes", "add", "third").stdout)
        finally:
            s.cleanup()


class SmtpLoginTests(unittest.TestCase):
    def test_refused_password_stops_after_one_attempt(self):
        import smtplib
        srv = MockSMTP("me@example.com", "right")
        try:
            with smtplib.SMTP("127.0.0.1", srv.port, timeout=5) as c:
                with self.assertRaises(smtplib.SMTPAuthenticationError):
                    channels._smtp_login(c, "me@example.com", "wrong")
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
