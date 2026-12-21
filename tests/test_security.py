import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "other-history"))

from scripts.core.security import redact_object, redact_secrets
from scripts.read_history import parser


class SecurityRedactionTests(unittest.TestCase):
    def test_preserves_trailing_punctuation_for_unquoted_values(self):
        cases = [
            ("(API_KEY=demo-secret-123).", "(API_KEY=[REDACTED])."),
            ("API_KEY=demo-secret-123,", "API_KEY=[REDACTED],"),
            ("SECRET=abc123; done", "SECRET=[REDACTED]; done"),
            ("（PASSWORD=hunter2）", "（PASSWORD=[REDACTED]）"),
            ("AUTH_TOKEN=tok_123。", "AUTH_TOKEN=[REDACTED]。"),
            ("ACCESS_TOKEN=a.b.c.", "ACCESS_TOKEN=[REDACTED]."),
            ("API_KEY=abc== ", "API_KEY=[REDACTED] "),
            ("PASSWORD=p@ss)word)", "PASSWORD=[REDACTED])"),
            ("API_KEY=x", "API_KEY=[REDACTED]"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(redact_secrets(raw), expected)

    def test_redacts_quoted_values_without_eating_trailing_punctuation(self):
        cases = [
            ('API_KEY="secret with spaces").', "API_KEY=[REDACTED])."),
            ("PASSWORD='p@ss)word!',", "PASSWORD=[REDACTED],"),
            ('SECRET="escaped \\"quote\\""]', "SECRET=[REDACTED]]"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(redact_secrets(raw), expected)

    def test_redacts_unclosed_quote_without_eating_trailing_punctuation(self):
        self.assertEqual(redact_secrets('API_KEY="abc).'), "API_KEY=[REDACTED]).")

    def test_redact_object_redacts_nested_strings(self):
        payload = {"msg": "(API_KEY=demo-secret-123).", "items": ["SECRET=abc; done", 123]}
        self.assertEqual(
            redact_object(payload),
            {"msg": "(API_KEY=[REDACTED]).", "items": ["SECRET=[REDACTED]; done", 123]},
        )

    def test_cli_does_not_accept_no_redact_flag(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                parser().parse_args(["read", "abcd1234", "--no-redact"])
        self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
