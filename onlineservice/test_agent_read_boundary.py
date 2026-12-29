from django.conf import settings
from django.test import SimpleTestCase
from django.urls import Resolver404, resolve


class AgentReadBoundaryTests(SimpleTestCase):
    def test_private_namespace_disabled_and_handoff_preserved(self):
        self.assertFalse(settings.AGENT_READ_ENABLED)
        with self.assertRaises(Resolver404):
            resolve("/internal/agent/v1/get_request/")
        self.assertEqual(resolve("/internal/flow/v1/exchange/").url_name, "flow_exchange")
        self.assertEqual(resolve("/login/").url_name, "login")
