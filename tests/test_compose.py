"""The Docker Compose files: docker/compose.yml, the single file each release publishes, and the
repository's docker-compose.yml, which runs the same services from a checkout."""

import copy
import tomllib
from pathlib import Path

import pytest
import yaml

from siftdog.policy import PolicySet

ROOT = Path(__file__).resolve().parent.parent
SINGLE = ROOT / "docker/compose.yml"
CHECKOUT = ROOT / "docker-compose.yml"

if not SINGLE.exists():  # the sdist ships the tests without the Docker files
    pytest.skip("the Compose files aren't in this checkout", allow_module_level=True)


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def test_single_file_carries_the_same_policy_as_the_checkout():
    inline = load(SINGLE)["services"]["api"]["environment"]["POLICY"]
    assert tomllib.loads(inline) == tomllib.loads((ROOT / "docker/policy.toml").read_text())


def test_single_file_policy_has_no_keys_of_its_own():
    """A key written in a published file would be the same, publicly known key on every
    install: keys are made with `siftdog keys create`."""
    inline = load(SINGLE)["services"]["api"]["environment"]["POLICY"]
    assert not PolicySet.load([], policy=inline).has_keys


def test_keys_are_kept_in_a_volume_so_a_new_container_keeps_them():
    """Without KEY_STORE the server would refuse to start (it listens on 0.0.0.0 with no keys);
    without the volume, recreating the container would lose every key."""
    api = load(SINGLE)["services"]["api"]
    assert api["environment"]["KEY_STORE"] == "/data/keys.json"
    assert api["environment"]["AUDIT_SIGNING_KEY"] == "/data/audit-signing-key.pem"
    assert "siftdog-data:/data # holds KEY_STORE" in SINGLE.read_text()
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ENV KEY_STORE=/data/keys.json\n" in dockerfile
    assert "ENV AUDIT_SIGNING_KEY=/data/audit-signing-key.pem\n" in dockerfile


def test_single_file_carries_the_checkouts_searxng_settings():
    content = load(SINGLE)["configs"]["searxng-settings"]["content"]
    assert content == (ROOT / "docker/searxng/settings.yml").read_text()


def test_inline_content_has_nothing_compose_would_interpolate():
    single = load(SINGLE)
    for text in (
        single["services"]["api"]["environment"]["POLICY"],
        single["configs"]["searxng-settings"]["content"],
    ):
        assert "$" not in text


def test_both_files_run_the_same_services():
    """Apart from where the policy and SearXNG's settings come from, and `build`."""
    single, checkout = copy.deepcopy(load(SINGLE)), copy.deepcopy(load(CHECKOUT))
    del single["services"]["api"]["environment"]["POLICY"]
    del single["services"]["searxng"]["configs"], single["configs"]
    api = checkout["services"]["api"]
    del api["build"], api["environment"]["POLICY_FILE"]
    api["volumes"].remove("./docker/policy.toml:/etc/siftdog/policy.toml:ro")
    del checkout["services"]["searxng"]["volumes"]
    assert single == checkout


def test_single_file_names_the_image_the_release_pins():
    """release.yml rewrites this exact line to the released version."""
    assert "    image: ghcr.io/siftdog/siftdog:latest\n" in SINGLE.read_text()


@pytest.mark.parametrize("path", [SINGLE, CHECKOUT])
def test_the_server_runs_without_privileges(path):
    api = load(path)["services"]["api"]
    assert api["read_only"] is True and api["cap_drop"] == ["ALL"]
    assert api["security_opt"] == ["no-new-privileges:true"]
    assert "\nUSER siftdog\n" in (ROOT / "Dockerfile").read_text()
