"""Resolve a pinned catalog through exactly one policy-approved transport."""

import io
import os
import re
import shutil
import subprocess  # nosec B404 - isolated git fetch of one explicit tag
import tarfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import Policy

VERSION = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[a-zA-Z0-9.-]+)?"
NAME = r"[a-zA-Z0-9][a-zA-Z0-9._-]*"
MAX_ARCHIVE = 512 * 1024 * 1024
ARTIFACTS = "@lgtm-hq/ai-skills-artifacts"


def _registry(scope: str) -> str:
    """Read registry locations only. Never forward credentials to redirects."""
    default = None
    scoped = None
    home = Path.home()
    for path in (home / ".bunfig.toml", Path("bunfig.toml")):
        if path.is_file():
            install = tomllib.loads(path.read_text(encoding="utf-8")).get("install", {})
            registry = install.get("registry")
            default = (
                registry.get("url") if isinstance(registry, dict) else registry
            ) or default
            scopes = install.get("scopes")
            if isinstance(scopes, dict):
                bare = scope.lstrip("@")
                special = scopes.get(bare) or scopes.get(f"@{bare}")
                scoped = (
                    special.get("url") if isinstance(special, dict) else special
                ) or scoped
    for path in (
        Path(os.environ.get("NPM_CONFIG_USERCONFIG", home / ".npmrc")),
        Path(".npmrc"),
    ):
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition("=")
                if key.strip() == scope + ":registry":
                    scoped = value.strip()
                elif key.strip() == "registry":
                    default = value.strip()
    override = os.environ.get("npm_config_registry") or os.environ.get(
        "NPM_CONFIG_REGISTRY"
    )
    result = str(scoped or override or default or "https://registry.npmjs.org").rstrip(
        "/"
    )
    url = urlsplit(result)
    if (
        not url.hostname
        or url.username
        or url.query
        or url.fragment
        or (
            url.scheme != "https"
            and not (
                url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1")
            )
        )
    ):
        raise InstallError("expected an HTTPS registry without embedded credentials")
    return result


def _fetch(url: str) -> bytes:
    """Fetch one fixed archive with bounded memory and time."""
    from http.client import HTTPConnection, HTTPException, HTTPSConnection

    original = urlsplit(url)
    for _ in range(4):
        parsed = urlsplit(url)
        if not parsed.hostname or parsed.username or parsed.fragment:
            raise InstallError("invalid catalog URL")
        if parsed.netloc != original.netloc and not (
            original.hostname == "github.com"
            and parsed.hostname == "release-assets.githubusercontent.com"
        ):
            raise InstallError("refusing cross-registry redirect")
        connection: HTTPConnection
        if parsed.scheme == "https":
            # nosemgrep - Python >=3.13 verifies TLS and hostnames by default.
            connection = HTTPSConnection(parsed.hostname, parsed.port, timeout=60)
        elif parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
            connection = HTTPConnection(parsed.hostname, parsed.port, timeout=60)
        else:
            raise InstallError("refusing insecure catalog URL")
        try:
            path = parsed.path + ("?" + parsed.query if parsed.query else "")
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.getheader("Location") or "")
                continue
            if response.status != 200:
                raise InstallError(f"catalog fetch returned HTTP {response.status}")
            data = response.read(MAX_ARCHIVE + 1)
            if len(data) > MAX_ARCHIVE:
                raise InstallError("catalog archive too large")
            return data
        except HTTPException as error:
            raise InstallError("invalid catalog HTTP response") from error
        finally:
            connection.close()
    raise InstallError("too many catalog redirects")


def _unpack(data: bytes, root: Path) -> None:
    """Accept only flat regular data files, never extract links or modes."""
    remaining = MAX_ARCHIVE
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or not re.fullmatch(
                r"package/[a-zA-Z0-9][a-zA-Z0-9._-]*", member.name
            ):
                raise InstallError("unsafe catalog archive entry")
            remaining -= member.size
            stream = archive.extractfile(member)
            if remaining < 0 or stream is None:
                raise InstallError("invalid catalog size")
            with (root / member.name.split("/")[1]).open("xb") as dest:
                shutil.copyfileobj(stream, dest)


def _git(url: str, tag: str, root: Path) -> None:
    """Fetch a single HTTPS tag without user config, hooks, checkout or submodules."""
    parsed = urlsplit(url)
    git = shutil.which("git")
    if (
        not git
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.query
        or parsed.fragment
    ):
        raise InstallError(
            "git transport needs git and an HTTPS URL without credentials"
        )
    env = {
        key: os.environ[key]
        for key in ("PATH", "SystemRoot", "WINDIR")
        if key in os.environ
    }
    env.update(
        HOME=str(root),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="https",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="http.followRedirects",
        GIT_CONFIG_VALUE_0="false",
    )
    for args in (
        ["init", "--bare", "--template=", "-q"],
        [
            "fetch",
            "--no-tags",
            "--depth=1",
            "--no-recurse-submodules",
            url,
            f"refs/tags/{tag}",
        ],
        ["archive", "--format=tar.gz", "--prefix=package/", "FETCH_HEAD:artifacts"],
    ):
        response = (
            subprocess.run(  # nosec B603 - fixed git operations and validated refs
                [git, *args],
                env=env,
                cwd=root,
                capture_output=True,
                timeout=120,
                check=True,
            )
        )
    _unpack(response.stdout, root)


@contextmanager
def resolve(source: str, policy: Policy) -> Iterator[tuple[Path, str | None]]:
    """Authorize before inspecting a local path, registry config or remote.

    Args:
        source: Explicit transport and pinned locator.
        policy: Effective consumer restrictions.

    Yields:
        Local artifact directory and expected release version.

    Raises:
        InstallError: For an invalid locator, forbidden access or failed transfer.
    """
    transport, separator, locator = source.partition(":")
    policy.require_transport(
        transport,
        local=source.startswith(f"npm:{ARTIFACTS}@")
        and bool(os.environ.get("_AI_SKILLS_CATALOG"))
        and source == os.environ.get("_AI_SKILLS_SOURCE"),
    )
    if not separator or not locator:
        raise InstallError("expected --from TRANSPORT:LOCATOR")
    if transport == "file":
        yield Path(locator), None
        return
    address, _, ref = locator.rpartition("@")
    version = ref if transport == "npm" else ref.removeprefix("v")
    if not re.fullmatch(VERSION, version) or (
        transport != "npm" and ref != f"v{version}"
    ):
        raise InstallError("expected a pinned release version")
    if transport == "npm":
        if not re.fullmatch(rf"@{NAME}/{NAME}", address):
            raise InstallError("expected npm:@scope/name@version")
        if source == os.environ.get("_AI_SKILLS_SOURCE") and os.environ.get(
            "_AI_SKILLS_CATALOG"
        ):
            yield Path(os.environ["_AI_SKILLS_CATALOG"]), version
            return
        scope, name = address.split("/")
        url = f"{_registry(scope)}/{address}/-/{name}-{version}.tgz"
    elif transport == "release-asset":
        if not re.fullmatch(rf"{NAME}/{NAME}", address):
            raise InstallError("expected release-asset:owner/repository@vVERSION")
        url = f"https://github.com/{address}/releases/download/{ref}/catalog.tgz"
    with TemporaryDirectory(prefix="ai-skills-") as directory:
        root = Path(directory)
        try:
            if transport == "git":
                _git(address, ref, root)
            else:
                _unpack(_fetch(url), root)
        except (OSError, tarfile.TarError, subprocess.SubprocessError) as error:
            raise InstallError(f"{transport} transfer failed: {error}") from error
        yield root, version
