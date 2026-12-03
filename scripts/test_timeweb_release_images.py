import subprocess
import unittest
from unittest.mock import Mock, patch

from scripts import timeweb_release_images as images


class ImageRotationTests(unittest.TestCase):
    def run_finish(self, running, verified, healthy="healthy"):
        calls = {
            ("compose", "-f", "docker-compose.yml", "ps", "-q", "web"): "web1",
            ("inspect", "--format", "{{.Image}}", "web1"): running,
            ("inspect", "--format", "{{.State.Health.Status}}", "web1"): healthy,
            ("exec", "web1", "printenv", "APP_BUILD_SHA"): "commit",
            ("image", "inspect", "--format", "{{.Id}}", "ghcr.io/example/app@digest"): running,
            ("image", "inspect", "--format", "{{.Id}}", images.VERIFIED): verified,
        }
        def docker(*args):
            if args[0] == "tag" or args[:2] == ("image", "prune"):
                return ""
            return calls[args]

        self.commands = Mock(side_effect=docker)
        with patch.object(images, "docker", self.commands), patch.object(images, "registry_ref", return_value="ref"), \
                patch.object(images, "prune_generations") as self.prune, \
                patch("sys.argv", ["rotate", "finish", "ghcr.io/example/app", "--revision", "commit", "--digest", "digest"]):
            images.main()

    def test_success_keeps_last_verified_even_after_failed_intermediate_release(self):
        self.run_finish("new", "good")
        self.prune.assert_called_once_with("ghcr.io/example/app", {"new", "good"})
        self.commands.assert_any_call("tag", "good", images.rollback_tag("good"))
        self.commands.assert_any_call("tag", "new", images.VERIFIED)

    def test_retry_same_image_preserves_previous_generation(self):
        self.run_finish("good", "good")
        self.prune.assert_not_called()
        self.assertFalse(any(c.args[0] == "tag" for c in self.commands.call_args_list))

    def test_unhealthy_release_does_not_rotate(self):
        with self.assertRaises(SystemExit):
            self.run_finish("new", "good", "unhealthy")
        self.prune.assert_not_called()
        self.assertFalse(any(c.args[0] == "tag" for c in self.commands.call_args_list))

    def test_unused_tag_requires_registry_proof(self):
        tags = "insflow-app-rollback:older\ninsflow-nginx-rollback:pinned\nother:latest"
        with patch.object(images, "docker", return_value=tags) as docker, \
                patch.object(images, "in_use", return_value=False), patch.object(images, "image_id", return_value="old"), \
                patch.object(images, "registry_ref", return_value="ref"), \
                patch.object(images, "recoverable", side_effect=subprocess.CalledProcessError(1, "manifest")) as check:
            images.prune_generations("repo", set())
        check.assert_called_once_with("old", "ref")
        self.assertEqual(docker.call_count, 1)
