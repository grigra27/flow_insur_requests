"""Pin the last healthy web image and rotate only this application's rollback tags."""
import argparse
import json
import subprocess

VERIFIED = "insflow-app-release:verified"
ROLLBACK_REPOS = {"insflow-app-rollback", "insflow-local-rollback", "insflow-rollback"}


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def image_id(ref):
    return docker("image", "inspect", "--format", "{{.Id}}", ref)


def metadata(ref, field):
    return json.loads(docker("image", "inspect", "--format", "{{json ." + field + "}}", ref)) or []


def rollback_tag(identity):
    return "insflow-app-rollback:" + identity.removeprefix("sha256:")


def registry_ref(identity, repo):
    return next((ref for ref in metadata(identity, "RepoDigests") if ref.startswith(repo + "@sha256:")), None)


def recoverable(identity, ref):
    """The remote linux/amd64 manifest must point to the exact local config digest."""
    if not ref:
        return False
    manifest = json.loads(docker("manifest", "inspect", ref))
    if "manifests" in manifest:
        child = next((m for m in manifest["manifests"] if m.get("platform", {}).get("os") == "linux"
                      and m["platform"].get("architecture") == "amd64"), None)
        if not child:
            return False
        manifest = json.loads(docker("manifest", "inspect", ref.split("@")[0] + "@" + child["digest"]))
    return manifest.get("config", {}).get("digest") == identity


def in_use(identity):
    containers = docker("ps", "-aq").split()
    return bool(containers) and identity in docker("inspect", "--format", "{{.Image}}", *containers).split()


def prune_generations(repo, keep):
    tags = docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").splitlines()
    for tag in tags:
        name, _, version = tag.partition(":")
        if name not in ROLLBACK_REPOS or version == "<none>":
            continue
        identity = image_id(tag)
        if identity in keep or in_use(identity):
            continue
        ref = registry_ref(identity, repo)
        try:
            if not recoverable(identity, ref):
                print("Keeping rollback without a matching registry manifest:", tag, flush=True)
                continue
        except subprocess.CalledProcessError:
            print("Keeping rollback until registry access is restored:", tag, flush=True)
            continue
        if image_id(tag) != identity or in_use(identity):
            continue
        docker("image", "rm", "--no-prune", tag)
        # Docker can retain an untagged repository digest after removing its local alias.
        if identity in docker("image", "ls", "--all", "--quiet", "--no-trunc").split():
            if not metadata(identity, "RepoTags") and not in_use(identity):
                docker("image", "rm", "--no-prune", ref)
        print("Removed old rollback:", tag, ref, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "finish"))
    parser.add_argument("repo")
    parser.add_argument("--digest")
    parser.add_argument("--revision")
    args = parser.parse_args()
    web = docker("compose", "-f", "docker-compose.yml", "ps", "-q", "web")
    running = docker("inspect", "--format", "{{.Image}}", web)
    if not registry_ref(running, args.repo):
        raise SystemExit("Running web image does not belong to the expected GHCR repository")
    if args.phase == "prepare":
        if not docker("image", "ls", "-q", VERIFIED):
            if docker("inspect", "--format", "{{.State.Health.Status}}", web) != "healthy":
                raise SystemExit("Cannot initialize rollback from an unhealthy web container")
            docker("tag", running, VERIFIED)
        elif running != image_id(VERIFIED):
            # A previous deploy may have replaced web and then failed its checks.
            docker("tag", running, rollback_tag(running))
        print("Protected web image:", running, "last verified:", image_id(VERIFIED))
        return

    if not args.digest or not args.revision:
        parser.error("finish requires --digest and --revision")
    if (running != image_id(args.repo + "@" + args.digest)
            or docker("exec", web, "printenv", "APP_BUILD_SHA") != args.revision
            or docker("inspect", "--format", "{{.State.Health.Status}}", web) != "healthy"):
        raise SystemExit("Web digest, revision or health differs from the expected release")

    previous = image_id(VERIFIED)
    if running != previous:
        docker("tag", previous, rollback_tag(previous))
        prune_generations(args.repo, {running, previous})
        docker("tag", running, VERIFIED)
    # Failed pulls/deploys may leave a build without a tag. Limit this to our CI images.
    label = "io.insflow.timeweb.application=" + args.repo.removeprefix("ghcr.io/")
    docker("image", "prune", "--force", "--filter", "label=" + label)
    print("Verified release:", running, "prior verified:", previous)


if __name__ == "__main__":
    main()
