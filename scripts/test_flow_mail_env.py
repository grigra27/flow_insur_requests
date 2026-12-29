import unittest

from scripts.flow_mail_env import POLIS_API, SCOPES, settings_for_release


class MailDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.env = {f"FLOW_MAIL_{k}_TOKEN": k + "_test_" * 7 for k in SCOPES}
        self.env.update(FLOW_MAIL_ENABLED="true", FLOW_MAIL_API_URL=POLIS_API)

    def test_off_by_default_and_separate_send_switch(self):
        self.assertEqual(settings_for_release({})["FLOW_MAIL_ENABLED"], "false")
        self.assertEqual(settings_for_release(self.env)["FLOW_MAIL_SEND_ENABLED"], "false")
        self.env["FLOW_MAIL_SEND_ENABLED"] = "1"
        for bad in ("", "0", "-1", "1.0", "1\nOTHER=1"):
            with self.assertRaises(ValueError):
                settings_for_release({**self.env, "FLOW_MAIL_OWNER_ID": bad})
        self.env["FLOW_MAIL_OWNER_ID"] = "23"
        self.assertEqual(settings_for_release(self.env)["FLOW_MAIL_OWNER_ONLY"], "true")
        self.assertEqual(settings_for_release(self.env)["FLOW_MAIL_OWNER_ID"], "23")
        self.assertEqual(settings_for_release(self.env)["FLOW_MAIL_SEND_ENABLED"], "true")
        self.env["FLOW_MAIL_ENABLED"] = "false"
        with self.assertRaises(ValueError):
            settings_for_release(self.env)

    def test_incomplete_or_mixed_credentials_are_rejected(self):
        for key in SCOPES:
            with self.subTest(key=key), self.assertRaises(ValueError):
                settings_for_release({**self.env, f"FLOW_MAIL_{key}_TOKEN": ""})
        for bad in ("x" * 32 + "\nOTHER=1", "$value", self.env["FLOW_MAIL_CHECK_TOKEN"]):
            with self.assertRaises(ValueError) as caught:
                settings_for_release({**self.env, "FLOW_MAIL_UPLOAD_TOKEN": bad})
            self.assertNotIn(bad, str(caught.exception))
        with self.assertRaises(ValueError):
            settings_for_release({**self.env, "FLOW_SERVICE_TOKEN": self.env["FLOW_MAIL_READ_TOKEN"]})

    def test_untrusted_target_rejected(self):
        for url in ("", POLIS_API + "?query", "https://other.invalid/internal/mail/v1"):
            with self.assertRaises(ValueError):
                settings_for_release({**self.env, "FLOW_MAIL_API_URL": url})
